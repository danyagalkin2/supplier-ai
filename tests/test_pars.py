import pytest

from evaluation.pars import run_synthetic, score_pars


def line(filename, price):
    return {"filename": filename, "line": 1, "price_rub": price}


def test_pars_reference_queries_and_counterexample():
    result = run_synthetic()
    assert [query["returned"] for query in result["queries"]] == [5, 2, 0, 5]
    assert all(not query["warnings"] for query in result["queries"])
    assert all(query["pars"] == 100 for query in result["queries"])
    assert result["mean_pars"] == 100
    assert result["counterexample"] == {
        "pars": 61.02,
        "precision_at_5": 0.6,
        "relevance": 0.6,
        "price_accuracy": 0.4,
        "ndcg_at_5": pytest.approx(0.8338401316),
    }


def test_pars_ties_duplicates_and_extra_rows():
    a, b = line("A.pdf", "15.00"), line("B.pdf", "15.00")
    assert score_pars([a, b], [b, a])["pars"] == 100
    duplicate = score_pars([a, b], [a, a])
    assert duplicate["relevance"] == duplicate["price_accuracy"] == 0.5
    assert duplicate["ndcg_at_5"] < 1
    extra = score_pars([a, b], [a, b, line("X.pdf", "10.00")])
    assert extra["ndcg_at_5"] == 1
    assert extra["pars"] < 100


def test_pars_prices_and_empty_reference():
    reference = [line("A.pdf", "120.00")]
    wrong_price = score_pars(reference, [line("A.pdf", "120.005")])
    assert wrong_price["price_accuracy"] == 0
    assert wrong_price["pars"] == 70
    assert score_pars(reference, [line("A.pdf", "120.004")])["pars"] == 100
    assert score_pars(reference, [])["pars"] == 0
    assert score_pars([], [])["pars"] == 100
    assert score_pars([], reference)["pars"] == 0
