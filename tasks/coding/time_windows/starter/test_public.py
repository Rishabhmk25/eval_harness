from windows import group_by_hour

def test_public_utc_buckets():
    res = group_by_hour(['2026-01-01T10:15:00Z', '2026-01-01T10:45:00Z'])
    assert res == {'2026-01-01T10': 2}
