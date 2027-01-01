from solution import is_palindrome


def test_empty() -> None:
    assert is_palindrome("") is True


def test_punctuation_only() -> None:
    assert is_palindrome("!!! --- ...") is True


def test_mixed_case() -> None:
    assert is_palindrome("A man, a plan, a canal: Panama") is True


def test_numeric() -> None:
    assert is_palindrome("12321") is True
    assert is_palindrome("12345") is False


def test_positive() -> None:
    assert is_palindrome("racecar") is True


def test_negative() -> None:
    assert is_palindrome("hello, world") is False
