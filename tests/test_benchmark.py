import csv
import json

from evaluation.benchmark import EVALUATION, evaluate, historical, read_json, save_report, score
from evaluation.scripts.import_workbook import parse_positions


def test_workbook_price_and_alternate():
    options = parse_positions("1. КП_0020 iPhone 16 Pro Max: 1599$/147108 руб.\n/\nКП_0001 iPhone 16 Pro Max: 147108 руб.")
    assert len(options) == 1 and len(options[0]) == 2
    result = score(options, [{"filename": "KP-0001.pdf", "model": "Apple iPhone 16 Pro Max",
                              "name": "Смартфон", "price_rub": 147108}])
    assert result["points"] == result["set_points"] == 1
    wrong = {"filename": "KP-0001.pdf", "model": "iPhone 16 Pro Max", "price_rub": 14710.80}
    result = score(options, [wrong])
    assert result["points"] == 0
    assert result["positions"][0]["reason"] == "Расходится цена в рублях"


def test_permutation_duplicates_and_empty_answer():
    a = {"document": "КП_1", "name": "A", "price_rub": "20.00"}
    b = {"document": "КП_2", "name": "B", "price_rub": "20.00"}
    reference = [[a], [b]]
    reverse = score(reference, [b, a])
    assert reverse["points"] == 0 and reverse["set_points"] == 2
    duplicate = score(reference, [a, a])
    assert duplicate["points"] == duplicate["set_points"] == 1
    assert score(reference, [])["set_points"] == 0


def test_live_reference_orders_price_ties_and_applies_pdf_corrections():
    def search(query):
        return {"results": []}

    report = evaluate(search, corpus={"documents": 32}, catalog_reference=True)
    queries = {row["id"]: row for row in report["queries"]}
    for query_id, ranks, docs in [
        ("Q3", [4, 5], ["КП_0002", "КП_0004"]),
        ("Q4", [2, 3, 4, 5], ["КП_0003", "КП_0010", "КП_0022", "КП_0006"]),
        ("Q5", [1, 2], ["КП_0011", "КП_0017"]),
    ]:
        positions = queries[query_id]["positions"]
        assert [positions[rank - 1]["expected"][0]["document"] for rank in ranks] == docs


def test_original_baselines_and_summary_discrepancy():
    cases = read_json(EVALUATION / "datasets/queries.json")["queries"]
    teams = read_json(EVALUATION / "baselines/historical.json")["teams"]
    rows = historical(cases, teams)
    assert [(r["points"], r["exact_points"], r["set_points"]) for r in rows] == [(21, 19, 22), (12, 5, 14), (14, 12, 18)]
    assert rows[1]["summary_text"] == "56% (14/25)"
    assert all(obs["repeat_identical"] for row in rows for obs in row["observations"])


def test_benchmark_calls_search_and_exports_each_format(tmp_path):
    seen = []
    def search(query):
        seen.append(query)
        return {"warnings": ["Неизвестная категория"], "results": []}

    report = evaluate(search, corpus={"documents": 73})
    save_report(report, tmp_path)
    assert len(seen) == len(set(seen)) == 5
    assert report["comparison"][-1]["points"] == 0
    assert report["comparison"][-1]["maximum"] == 25
    assert json.loads((tmp_path / "latest.json").read_text())["queries"][4]["returned"] == 0
    assert len(list(csv.DictReader((tmp_path / "latest.csv").read_text().splitlines()))) == 20
    assert "14/25" in (tmp_path / "latest.md").read_text()


def test_benchmark_uses_phone_fixture_for_excel_reference():
    from evaluation.benchmark import ROOT, expected_corpus

    archive, hashes = expected_corpus()

    assert archive == ROOT / "demo/benchmark_phones/Смартфоны-для-загрузки.zip"
    assert len(hashes) == 16


def test_synthetic_phone_documents_preserve_dollar_prices_and_exchange_rate():
    from backend.app.parsing import parse_pdf
    from demo.scripts.generate_benchmark_phones import DEST

    parsed = parse_pdf(DEST / "КП_0020_ДЕМО_смартфоны.pdf")
    oneplus = next(item for item in parsed["items"] if item["name"] == "OnePlus 13")

    assert oneplus["category"] == "Смартфоны"
    assert (oneplus["brand"], oneplus["model"]) == ("OnePlus", "OnePlus 13")
    assert (oneplus["price"], oneplus["currency"], oneplus["exchange_rate"]) == ("850", "USD", "92")


def test_phone_fixture_keeps_nonmatching_memory_models_below_threshold():
    from demo.scripts.generate_benchmark_phones import offers

    rows = offers()

    assert rows["КП_0002"][("Huawei Pura 80", "71900.00")]["Встроенная память"] == "256 ГБ"
    assert rows["КП_0007"][("Realme GT 6", "45990.00")]["Встроенная память"] == "256 ГБ"
