from retry import run_with_retry

def call(fn, max_attempts=3):
    return run_with_retry(fn, max_attempts)
