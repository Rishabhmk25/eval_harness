import os
import tempfile
from pathlib import Path

def atomic_write(target: Path, writer) -> None:
    dest = Path(target)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix='.export-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            writer(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, dest)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
