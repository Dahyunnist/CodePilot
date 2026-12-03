from solution import normalize_status

def test_zero_is_preserved():
    assert normalize_status(0) == 0

def test_missing_status_defaults():
    assert normalize_status(None) == 200
