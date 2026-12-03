from solution import parse_config

def test_comment_line_is_ignored():
    assert parse_config('# generated comment') == {}

def test_regular_pair():
    assert parse_config('x=1') == {'x': '1'}
