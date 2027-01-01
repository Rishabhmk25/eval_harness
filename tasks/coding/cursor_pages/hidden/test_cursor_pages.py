from pagination import collect_all

def test_single_page():
    assert collect_all(lambda c: (['a'], None)) == ['a']

def test_empty_intermediate_page_continues():
    pages = {None: ([1], 'c1'), 'c1': ([], 'c2'), 'c2': ([2, 3], None)}
    assert collect_all(lambda c: pages[c]) == [1, 2, 3]

def test_all_empty_pages():
    pages = {None: ([], 'c1'), 'c1': ([], None)}
    assert collect_all(lambda c: pages[c]) == []
