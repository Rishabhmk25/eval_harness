from ranking import rank_page

def test_public_scores():
    items = [{'id': 'b', 'score': 1}, {'id': 'a', 'score': 5}]
    assert [x['id'] for x in rank_page(items, 0, 2)] == ['a', 'b']
