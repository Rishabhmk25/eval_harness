from pathlib import Path
import pytest
from exporter import atomic_write

def test_preserves_prior_export_on_failure(tmp_path: Path):
    p = tmp_path / 'out.txt'
    p.write_text('original', encoding='utf-8')
    def boom(s):
        s.write('partial')
        raise RuntimeError('disk fail')
    with pytest.raises(RuntimeError, match='disk fail'):
        atomic_write(p, boom)
    assert p.read_text(encoding='utf-8') == 'original'
    assert [x.name for x in tmp_path.iterdir()] == ['out.txt']
