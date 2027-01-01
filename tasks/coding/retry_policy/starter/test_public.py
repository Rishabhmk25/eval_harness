from retry import run_with_retry

def test_public_first_try():
    assert run_with_retry(lambda: 'ok', 3) == 'ok'
