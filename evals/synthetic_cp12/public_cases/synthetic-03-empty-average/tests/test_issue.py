from solution import average

def test_empty_values():
    assert average([]) == 0.0

def test_regular_values():
    assert average([2, 4]) == 3.0
