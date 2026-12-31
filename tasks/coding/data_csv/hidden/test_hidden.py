from data_csv import parse_rows


def test_quoted():
    assert parse_rows('"a,b","say ""hi"""') == [["a,b", 'say "hi"']]


def test_embedded():
    assert parse_rows('1,"a\r\n\r\nb"\r\n') == [["1", "a\r\n\r\nb"]]


def test_empty():
    assert parse_rows('\n,\n""\n') == [["", ""], [""]]
