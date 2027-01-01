from pagination import collect_all

def test_public_two_pages():
    pages = {None: ([1, 2], 'c1'), 'c1': ([3], None)}
    assert collect_all(lambda c: pages[c]) == [1, 2, 3]
