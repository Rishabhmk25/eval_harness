from windows import group_by_hour

def test_equivalent_instants_different_offsets():
    ts = ['2026-01-01T10:00:00+00:00', '2026-01-01T15:30:00+05:30', '2026-01-01T05:10:00-05:00']
    assert group_by_hour(ts) == {'2026-01-01T10': 3}

def test_date_rollover_to_utc():
    assert group_by_hour(['2026-01-01T23:30:00-02:00']) == {'2026-01-02T01': 1}
