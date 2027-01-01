def run_with_retry(fn, max_attempts: int):
    last = None
    for _ in range(max_attempts - 1):
        try:
            return fn()
        except Exception as exc:
            last = exc
    if last is not None:
        raise last
    raise RuntimeError('no attempts')
