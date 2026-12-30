"""Bounded workspace I/O for the runner. Invoke with python -I."""

import errno
import os
import stat
import sys

LIMIT = 1024 * 1024
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def transfer(action: str, path: str) -> None:
    report = action == "report" and path == "grade.xml"
    limit = 8 * LIMIT if report else LIMIT
    parts = path.split("/")
    if not report and action not in ("read", "write"):
        raise ValueError("invalid action")
    if any(p in ("", ".", "..") or "\\" in p for p in parts):
        raise ValueError("invalid workspace request")
    writing = action == "write"
    data = sys.stdin.buffer.read(LIMIT + 1) if writing else b""
    if len(data) > LIMIT:
        raise ValueError("file too large")

    # Pin every directory across lookup and open, even if its name changes.
    parent = os.open("/reports" if report else "/workspace", DIRECTORY)
    try:
        for component in parts[:-1]:
            child = os.open(component, DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        flags = os.O_WRONLY | os.O_CREAT if writing else os.O_RDONLY
        fd = os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    finally:
        os.close(parent)

    # Delay truncation until the opened inode has passed validation.
    with os.fdopen(fd, "wb" if writing else "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a single-link regular file")
        if writing:
            stream.truncate(0)
            stream.write(data)
        else:
            if info.st_size > limit:
                raise ValueError("file too large")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError("file too large")
            sys.stdout.buffer.write(data)


if __name__ == "__main__":
    try:
        transfer(*sys.argv[1:])
    except (
        FileNotFoundError,
        NotADirectoryError,
        IsADirectoryError,
        PermissionError,
        ValueError,
    ) as error:
        print(error, file=sys.stderr)
        sys.exit(65)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENXIO, errno.ENAMETOOLONG):
            print(error, file=sys.stderr)
            sys.exit(65)
        sys.exit(str(error))
