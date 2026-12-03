from solution import lookup

def test_case_insensitive_key():
    assert lookup({'Revenue': 12}, 'revenue') == 12

def test_missing_key():
    assert lookup({'Revenue': 12}, 'cost') is None
