from solution import in_range

def test_end_date_is_inclusive():
    assert in_range('2026-10-07', '2026-10-01', '2026-10-07') is True

def test_after_end_is_rejected():
    assert in_range('2026-10-08', '2026-10-01', '2026-10-07') is False
