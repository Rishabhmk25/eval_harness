import pytest
from importer import records
from lines import physical_lines


def test_all_split_positions():
    raw = '\ufeffkey,name\r\n1,"hé\r\n""two"""\n\n2,\ufeffend'.encode()
    for i in range(len(raw) + 1):
        chunks = [raw[:i], b"", raw[i:]]
        assert list(physical_lines(iter(chunks))) == [
            "key,name\r\n",
            '1,"hé\r\n',
            '""two"""\n',
            "\n",
            "2,\ufeffend",
        ]
        assert list(records(iter(chunks))) == [
            {"key": "1", "name": 'hé\r\n"two"'},
            {"key": "2", "name": "\ufeffend"},
        ]


def test_byte_at_a_time_and_terminators():
    raw = 'a,b\n"😀,x",\r\n"",  \n'.encode()
    assert list(records(bytes([n]) for n in raw)) == [{"a": "😀,x", "b": ""}, {"a": "", "b": "  "}]
    assert list(physical_lines([b"", b"\n", b"\r", b"\n"])) == ["\n", "\r\n"]


def test_lazy():
    def source():
        yield b"a,b\n1,2\n"
        raise AssertionError("read past complete row")

    assert next(iter(records(source()))) == {"a": "1", "b": "2"}
    assert next(iter(physical_lines(source()))) == "a,b\n"


def test_bad_input():
    with pytest.raises(ValueError):
        list(physical_lines([b"\xef", b"\xbb"]))
    for raw in [b"", b"\n", b"a,a\n", b"a,\n", b"a,b\n1", b"a\n1,2", b'a\n"x', b"a\n\xe2\x82"]:
        with pytest.raises(ValueError):
            list(records([raw]))
