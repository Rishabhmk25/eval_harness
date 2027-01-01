from reconciler import reconcile


def test_create_zero():
    assert reconcile({}, [("north", "book", 1, 0)]) == (
        {("north", "book"): (1, 0)},
        [("north", "book", None, 0)],
    )
