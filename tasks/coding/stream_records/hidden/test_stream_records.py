from stream import read_lines

def test_split_utf8_and_missing_final_newline():
    data = 'café\nπ'.encode('utf-8')
    chunks = [data[:4], data[4:6], data[6:]]
    assert list(read_lines(chunks)) == ['café', 'π']
