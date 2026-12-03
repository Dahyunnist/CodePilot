from solution import money

def test_decimal_half_up():
    assert money('2.675') == '2.68'

def test_negative_half_up():
    assert money('-2.675') == '-2.68'
