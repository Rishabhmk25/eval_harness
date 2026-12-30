from ranking import rank_page

def test_ties_across_page_boundary():
    items = [{'id': 'd', 'score': 10}, {'id': 'b', 'score': 10}, {'id': 'c', 'score': 10}, {'id': 'a', 'score': 10}]
    p0 = [x['id'] for x in rank_page(items, 0, 2)]
    p1 = [x['id'] for x in rank_page(items, 1, 2)]
    assert p0 == ['a', 'b']
    assert p1 == ['c', 'd']
