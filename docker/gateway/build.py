"""Stage only trusted runtime modules and installed locked dependencies for Docker."""

import subprocess
import tarfile
import tempfile
import tomllib
from importlib.metadata import distribution
from pathlib import Path

packages = {p["name"]: p for p in tomllib.loads(Path("uv.lock").read_text())["package"]}
pending = ["openai", "pyyaml"]
seen = set()
with tempfile.TemporaryFile() as context:
    with tarfile.open(fileobj=context, mode="w:gz", compresslevel=1) as tar:
        tar.add("docker/gateway/Dockerfile", "Dockerfile")
        modules = [
            "__init__",
            "artifacts",
            "budgets",
            "events",
            "llm",
            "planner",
            "ratelimit",
            "runner",
            "sandbox",
            "tasks",
            "types",
            "scorers/__init__",
            "scorers/coding",
            "scorers/tools",
            "proxy/__init__",
            "proxy/accounting",
            "proxy/identity",
            "proxy/server",
            "proxy/control",
            "proxy/service",
        ]
        for module in modules:
            path = f"harness/{module}.py"
            tar.add(path, "app/" + path)
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            package = packages[name]
            dist = distribution(name)
            if dist.version != package["version"]:
                raise RuntimeError(f"Run uv sync --locked to install {name}")
            pending.extend(
                d["name"]
                for d in package.get("dependencies", [])
                if "marker" not in d or d["marker"] == "sys_platform != 'emscripten'"
            )
            for file in dist.files or []:
                if ".." in file.parts or file.is_absolute() or file.suffix == ".pyc":
                    continue
                tar.add(dist.locate_file(file), "app/" + str(file), recursive=False)
    context.seek(0)
    subprocess.run(
        ["docker", "build", "--network=none", "-t", "eval-harness-gateway:base", "-"],
        stdin=context,
        check=True,
    )
