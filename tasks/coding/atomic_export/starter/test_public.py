from pathlib import Path
from exporter import atomic_write

def test_public_writes_file(tmp_path: Path):
    p = tmp_path / 'out.txt'
    atomic_write(p, lambda s: s.write('hello'))
    assert p.read_text(encoding='utf-8') == 'hello'
