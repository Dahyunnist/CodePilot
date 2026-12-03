from solution import display_name

def test_missing_name():
    assert display_name({}) == ''

def test_present_name():
    assert display_name({'name': ' Ada '}) == 'Ada'
