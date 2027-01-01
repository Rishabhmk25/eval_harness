import pytest
from retry import run_with_retry

def test_success_on_final_permitted_attempt():
    calls = 0
    def flaky():
        nonlocal calls
        calls += 1
        if calls < 3:
            raise RuntimeError('fail')
        return 'recovered'
    assert run_with_retry(flaky, 3) == 'recovered'
    assert calls == 3

def test_exhaustion_reraises():
    calls = 0
    def always():
        nonlocal calls
        calls += 1
        raise ValueError('boom')
    with pytest.raises(ValueError, match='boom'):
        run_with_retry(always, 2)
    assert calls == 2
