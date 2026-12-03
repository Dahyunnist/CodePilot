from solution import attempt_count

def test_two_retries_include_initial_attempt():
    assert attempt_count(2) == 3

def test_zero_retries_still_attempts_once():
    assert attempt_count(0) == 1
