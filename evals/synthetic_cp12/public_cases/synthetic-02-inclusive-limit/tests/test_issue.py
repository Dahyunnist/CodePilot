from solution import within

def test_upper_boundary_is_inclusive():
    assert within(10, 0, 10) is True

def test_outside_is_rejected():
    assert within(11, 0, 10) is False
