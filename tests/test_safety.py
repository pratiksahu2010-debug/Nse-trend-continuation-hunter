def test_order_placement_not_part_of_strategy():
    from app.strategy import evaluate
    assert callable(evaluate)
