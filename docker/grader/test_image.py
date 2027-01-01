"""Baked-in smoke test verifying the offline grader base image."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def test_non_root_and_writable_mounts() -> None:
    assert os.geteuid() != 0
    for mount in (Path("/workspace"), Path("/reports"), Path("/tmp")):
        assert mount.is_dir(), f"Missing mount {mount}"
        with tempfile.NamedTemporaryFile(dir=mount, delete=True) as tmp:
            tmp.write(b"ok")
            tmp.flush()


def test_trusted_pytest_config_is_outside_workspace() -> None:
    cfg = Path("/opt/grader/pytest.ini")
    assert cfg.is_file()
    assert "[pytest]" in cfg.read_text(encoding="utf-8")
