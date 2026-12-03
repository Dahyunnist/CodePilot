import pytest
from solution import chunks

def test_non_positive_size_rejected():
    with pytest.raises(ValueError, match='size'):
        chunks([1, 2], 0)

def test_regular_chunks():
    assert chunks([1, 2, 3], 2) == [[1, 2], [3]]
