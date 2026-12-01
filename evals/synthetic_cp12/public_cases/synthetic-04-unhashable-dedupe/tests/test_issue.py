from solution import unique

def test_json_objects():
    assert unique([{'k': 1}, {'k': 1}, {'k': 2}]) == [{'k': 1}, {'k': 2}]

def test_preserves_order():
    assert unique(['b', 'a', 'b']) == ['b', 'a']
