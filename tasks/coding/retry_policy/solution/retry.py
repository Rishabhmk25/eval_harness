def run_with_retry(fn, max_attempts: int):
    if max_attempts < 1:
        raise ValueError('max_attempts must be >= 1')
    last = None
    for _ in range(max_attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
    assert last is not None
    raise last
