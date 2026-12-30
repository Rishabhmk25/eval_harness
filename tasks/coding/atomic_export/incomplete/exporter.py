from pathlib import Path

def atomic_write(target: Path, writer) -> None:
    with Path(target).open('w', encoding='utf-8') as f:
        writer(f)
