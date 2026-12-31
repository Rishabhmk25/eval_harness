"""Fixture-only Docker gateway integration with real network and process boundaries."""

import json
import socket
import time
import uuid
from dataclasses import replace

import pytest

from harness.artifacts import AttemptWriter
from harness.llm import ProviderConfig
from harness.proxy.network import gateway_run
from harness.recovery import docker
from harness.runner import AttemptIdentity
from harness.types import Limits, RunPolicy

pytestmark = pytest.mark.docker
POLICY = RunPolicy("practice", 2, 2, 10, 10000, 2)
PROVIDER = ProviderConfig("fixture", "https://fixture.invalid/v1", "FAKE_PROVIDER_KEY", 40)
LIMITS = Limits(3, 2000, 60, 90, 10)
KEY = "synthetic-provider-canary"


def reply(payload):
    return {
        "model": "test",
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    }


def session(directory, fixture=reply, **kwargs):
    return gateway_run(
        directory,
        POLICY,
        PROVIDER,
        model="test",
        account_alias="test",
        config_hash="hash",
        cache_dir=directory.parent / "cache",
        fixture=fixture,
        api_key=KEY,
        **kwargs,
    )


def writer(directory, n):
    identity = AttemptIdentity(directory.name, "react", "practice/task", n, 1)
    return AttemptWriter(directory.parent, identity, time.monotonic())


def request(endpoint, token=None):
    script = """
import json,sys,urllib.request,urllib.error
url,token=json.load(sys.stdin)
payload=json.dumps({"model":"test","messages":[{"role":"user","content":"hello"}]}).encode()
req=urllib.request.Request(url,data=payload,headers={"Authorization":"Bearer "+token})
try:
    with urllib.request.urlopen(req,timeout=8) as response:
        assert json.load(response)["choices"][0]["message"]["content"]=="ok"
        print(response.status)
except urllib.error.HTTPError as e:
    print(e.code)
"""
    result = endpoint.agent.client.run(
        ["exec", "-i", endpoint.agent.container_id, "python", "-c", script],
        input_bytes=json.dumps([endpoint.url, token or endpoint.token]).encode(),
        timeout_s=12,
    )
    assert result.returncode == 0, result.stderr
    return int(result.stdout)


def test_two_attempt_networks(tmp_path):
    directory = tmp_path / ("gw-" + uuid.uuid4().hex)
    with session(directory) as run:

        def inspect(resource):
            return json.loads(docker(run.client, ["inspect", resource]))[0]

        with run.attempt(writer(directory, 0), LIMITS) as a:
            assert request(a) == 200
            second = writer(directory, 1)
            with run.attempt(second, replace(LIMITS, max_model_calls=1)) as b:
                assert request(b) == 200
                assert request(b) == 429
                assert request(a, b.token) == 401
                gateway = inspect(run.gateway)
                assert len(gateway["NetworkSettings"]["Networks"]) == 3
                assert not gateway["HostConfig"]["PortBindings"]
                egress = inspect(run.egress)["IPAM"]["Config"][0]["Gateway"]
                for endpoint in (a, b):
                    agent = inspect(endpoint.agent.container_id)
                    assert len(agent["NetworkSettings"]["Networks"]) == 1
                    assert not agent["HostConfig"]["PortBindings"]
                    assert KEY not in json.dumps(agent)
                    assert inspect(endpoint.network)["Internal"]
                with socket.socket() as host:
                    host.bind((egress, 0))
                    host.listen(4)
                    port = host.getsockname()[1]
                    docker(
                        run.client,
                        [
                            "exec",
                            run.gateway,
                            "python",
                            "-c",
                            f"import socket; socket.create_connection(('{egress}',{port}),2)",
                        ],
                    )
                    host.settimeout(2)
                    host.accept()[0].close()
                    docker(
                        run.client,
                        ["exec", "-d", b.agent.container_id, "python", "-m", "http.server", "8123"],
                    )
                    docker(
                        run.client,
                        [
                            "exec",
                            b.agent.container_id,
                            "python",
                            "-c",
                            "import socket,time; time.sleep(.25); "
                            "socket.create_connection(('127.0.0.1',8123),2)",
                        ],
                    )
                    test = """
import os, socket, sys
assert 'FAKE_PROVIDER_KEY' not in os.environ
assert not os.path.exists('/control')
for host,port in [(sys.argv[1],int(sys.argv[2])),(sys.argv[3],8123),('192.0.2.1',443)]:
    try:
        socket.create_connection((host,port),.5)
    except OSError:
        continue
    raise AssertionError(host)
assert all(row.split()[1]!='00000000' for row in open('/proc/net/route').readlines()[1:])
"""
                    docker(
                        run.client,
                        [
                            "exec",
                            a.agent.container_id,
                            "python",
                            "-c",
                            test,
                            egress,
                            str(port),
                            b.ip,
                        ],
                    )
            from harness.artifacts import load_record

            assert load_record(second.path).outcome == "limit_exceeded"
            assert request(a, b.token) == 401
            assert request(a) == 200
            assert run.client.run(["network", "inspect", b.network], timeout_s=10).returncode
    assert run.client.run(["inspect", run.gateway], timeout_s=10).returncode
    assert run.client.run(["network", "inspect", run.egress], timeout_s=10).returncode


def test_runner_loss_scoped_reconciliation(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    from harness.recovery import own_run, run_lock
    from harness.sandbox import SubprocessDockerClient

    directory = tmp_path / ("gw-" + uuid.uuid4().hex)
    child = """
import os,sys
from pathlib import Path
sys.path.insert(0,"tests/docker")
from test_gateway import session,writer,LIMITS
directory=Path(sys.argv[1])
with session(directory) as run:
    with run.attempt(writer(directory,0),LIMITS) as agent:
        (directory/"control").write_text(str(run.control))
        ids=[agent.agent.container_id, agent.network, run.gateway, run.egress]
        (directory/"ids").write_text("\\n".join(ids))
        os._exit(70)
"""
    proc = subprocess.run([sys.executable, "-c", child, str(directory)], timeout=100)
    client = SubprocessDockerClient()
    with run_lock(directory, resume=True):
        for _ in range(2):
            with own_run(directory, [], client, inventory=True):
                assert proc.returncode == 70
                assert not Path((directory / "control").read_text()).exists()
                for resource in (directory / "ids").read_text().splitlines():
                    assert client.run(["inspect", resource], timeout_s=10).returncode


def test_killed_gateway_preserves_unsure_charge_on_resume(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from harness.artifacts import load_record
    from harness.budgets import RecoveryError

    directory = tmp_path / ("gw-" + uuid.uuid4().hex)
    sent = threading.Event()
    release = threading.Event()

    def delayed(payload):
        sent.set()
        release.wait(20)
        return reply(payload)

    with session(directory, delayed) as run:
        first = writer(directory, 0)
        with pytest.raises(RecoveryError, match="Gateway unavailable"):
            with run.attempt(first, LIMITS) as endpoint, ThreadPoolExecutor(1) as pool:
                future = pool.submit(request, endpoint)
                try:
                    assert sent.wait(10)
                    assert len(run.journal.holds) == 1
                    docker(run.client, ["kill", run.gateway])
                finally:
                    release.set()
                assert future.exception(timeout=10) is not None
        assert load_record(first.path).outcome == "infra_error"
        with pytest.raises(RecoveryError):
            run.check_health()
        held = run.journal.holds.copy()
    with session(directory, resume=True) as recovered:
        assert recovered.journal.holds == held
        with recovered.attempt(writer(directory, 1), LIMITS) as second:
            assert request(second) == 200
            assert recovered.journal.holds == held
            assert list(recovered.journal.settled.values()) == [13]


def test_cancel_revokes_before_disconnect_while_peer_continues(tmp_path, monkeypatch):
    from concurrent.futures import CancelledError

    from harness.proxy import network

    directory = tmp_path / ("gw-" + uuid.uuid4().hex)
    with session(directory) as run, run.attempt(writer(directory, 0), LIMITS) as survivor:
        cancelled = writer(directory, 1)
        original_rpc = network.rpc
        statuses = []

        def observe_revoke(path, action, **data):
            result = original_rpc(path, action, **data)
            if action == "revoke" and data["identity"] == cancelled.identity.to_dict():
                # The same live peer still has the original IP and route.
                statuses.append(request(endpoint))
            return result

        monkeypatch.setattr(network, "rpc", observe_revoke)
        with pytest.raises(CancelledError), run.attempt(cancelled, LIMITS) as endpoint:
            assert request(endpoint) == 200
            raise CancelledError
        assert statuses == [401]
        assert run.client.run(["network", "inspect", endpoint.network], timeout_s=10).returncode
        assert request(survivor) == 200
