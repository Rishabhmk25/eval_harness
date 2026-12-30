"""Supervise one command inside a Linux worker, including detached descendants."""

import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

PR_SET_CHILD_SUBREAPER = 36


def reap_descendants(deadline: float) -> None:
    # As the nearest subreaper we adopt orphans even across setsid(). Each
    # killed generation exposes its surviving children to the next pass.
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("Could not confirm descendant cleanup")
        if pid:
            continue
        for child in Path("/proc/thread-self/children").read_text().split():
            # Direct children cannot have their PID reused until we reap them.
            os.kill(int(child), signal.SIGKILL)
        time.sleep(0.005)


def supervise(argv: list[str], timeout: float, grace: float) -> str:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot supervise orphaned descendants")

    deadline = time.monotonic() + timeout
    try:
        command = subprocess.Popen(argv, start_new_session=True)
    except (FileNotFoundError, PermissionError) as error:
        print(error, file=sys.stderr)
        return "127" if isinstance(error, FileNotFoundError) else "126"

    try:
        code = command.wait(timeout=max(0, deadline - time.monotonic()))
        status = str(code if code >= 0 else 128 - code)
    except subprocess.TimeoutExpired:
        os.killpg(command.pid, signal.SIGKILL)
        command.wait(timeout=grace)
        status = "timeout"

    reap_descendants(min(deadline, time.monotonic()) + grace)
    return status


if __name__ == "__main__":
    status = supervise(sys.argv[3:], float(sys.argv[1]), float(sys.argv[2]))
    # Only the supervisor exits zero with a final status after confirmed cleanup.
    sys.stderr.buffer.write(b"\0harness-exit:" + status.encode("ascii"))
