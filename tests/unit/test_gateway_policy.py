"""Gateway admission tests using a local HTTP listener and a fake transport."""

import json
import threading
from http.client import HTTPConnection
from unittest.mock import Mock

import pytest

from harness.llm import OpenAICompatibleLLM, ProviderConfig
from harness.proxy.server import CHAT_COMPLETIONS_PATH, RequestPolicy, create_gateway_server
from harness.runner import AttemptIdentity

URL = "https://fixture.invalid/v1"
BODY = {"model": "fixed", "messages": [{"role": "user", "content": "hello"}]}


def client(transport):
    return OpenAICompatibleLLM(
        model="fixed",
        config=ProviderConfig("fake", URL, "FAKE_KEY", 40),
        sampling={"temperature": 0},
        transport=transport,
    )


def test_rejected_requests_never_dispatch():
    upstream = Mock(return_value={"model": "fixed", "choices": [{"message": {"content": "ok"}}]})
    policy = RequestPolicy("fixed", upstream=URL, temperature=0, max_bytes=256)
    with create_gateway_server(client(upstream), policy=policy) as server:
        token = server.credentials.issue(AttemptIdentity("run", "react", "practice/task", 0, 1))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def send(data, headers=None):
            conn = HTTPConnection(*server.server_address[:2], timeout=3)
            try:
                conn.request(
                    "POST",
                    CHAT_COMPLETIONS_PATH,
                    data,
                    {"Authorization": f"Bearer {token}", **(headers or {})},
                )
                return conn.getresponse().status
            finally:
                conn.close()

        try:
            for changes in (
                {"model": "other"},
                {"model": None},
                {"stream": True},
                {"stream": 0},
                {"temperature": True},
                {"temperature": 0.1},
                {"top_p": 1},
                {"seed": 0},
                {"upstream": "https://other.invalid"},
                {"base_url": URL},
                {"max_tokens": 99},
                {"extra_headers": {}},
                {"messages": []},
                {"messages": [None]},
                {"messages": [{"role": "user", "content": "ok", "url": URL}]},
                {"tools": [{"type": "function", "function": {"name": "x", "url": URL}}]},
            ):
                assert send(json.dumps({**BODY, **changes})) == 400
            for data in [
                b"{}",
                b"[]",
                b"{",
                b"\xff",
                b'{"model":"x",' + json.dumps(BODY).encode()[1:],
                json.dumps({**BODY, "temperature": float("nan")}).encode(),
            ]:
                assert send(data) == 400
            assert send(b"x" * 257) == 413
            assert send(b"", {"Content-Length": "-1"}) == 400
            assert send(b"", {"Transfer-Encoding": "chunked"}) == 400
            upstream.assert_not_called()
            valid = json.dumps({**BODY, "temperature": 0.0, "stream": False}).encode()
            assert send(valid.ljust(256)) == 200
            upstream.assert_called_once()
            assert upstream.call_args.args[0]["temperature"] == 0
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize(
    "override",
    [
        {"model": "other"},
        {"upstream": "https://other.invalid/v1"},
        {"upstream": None},
        {"upstream": "http://fixture.invalid"},
        {"upstream": "https://user:pass@fixture.invalid"},
        {"temperature": 1},
        {"temperature": False},
        {"top_p": 0},
        {"max_bytes": -1},
    ],
)
def test_misconfigured_gateway_fails_before_listening(override):
    upstream = Mock()
    with pytest.raises(ValueError):
        policy = RequestPolicy(**{"model": "fixed", "upstream": URL, "temperature": 0, **override})
        create_gateway_server(client(upstream), policy=policy)
    upstream.assert_not_called()
