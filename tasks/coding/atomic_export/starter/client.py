from exporter import atomic_write

def export_text(path, text):
    atomic_write(path, lambda s: s.write(text))
