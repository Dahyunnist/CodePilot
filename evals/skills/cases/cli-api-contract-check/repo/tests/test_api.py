from client import consume
from service import paginate


def test_first_page_keeps_zero_cursor_and_shared_fields():
    page = paginate(["a", "b", "c"], 0, 2)
    assert page == {"items": ["a", "b"], "next_cursor": 2}
    assert consume(page) == (["a", "b"], 2)


def test_last_page_uses_null_cursor():
    page = paginate(["a", "b", "c"], 2, 2)
    assert page == {"items": ["c"], "next_cursor": None}
    assert consume(page) == (["c"], None)
