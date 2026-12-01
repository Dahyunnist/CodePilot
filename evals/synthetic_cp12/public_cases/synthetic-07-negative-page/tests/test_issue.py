from solution import page

def test_negative_offset_clamps_to_start():
    assert page(['a', 'b', 'c'], -1, 2) == ['a', 'b']

def test_regular_page():
    assert page(['a', 'b', 'c'], 1, 2) == ['b', 'c']
