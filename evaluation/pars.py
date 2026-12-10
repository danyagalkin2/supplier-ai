"""Offline PARS scoring and replay on a synthetic catalog."""
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from math import log2
from pathlib import Path
from statistics import mean

LIMIT = 5
KOPECK = Decimal("0.01")
FIXTURE = Path(__file__).with_name("datasets") / "pars-synthetic.json"


def offer_key(offer):
    return offer["filename"], offer["line"]


def money(value):
    try:
        price = Decimal(str(value))
        if price.is_finite() and price > 0:
            return price.quantize(KOPECK, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    return None


def dcg(grades):
    return sum((2**grade - 1) / log2(rank + 1) for rank, grade in enumerate(grades, 1))


def score_pars(reference, results, *, descending=False):
    """Score one query. Reference contains all eligible offers and their verified prices."""
    prices = {offer_key(offer): money(offer["price_rub"]) for offer in reference}
    if len(prices) != len(reference) or None in prices.values():
        raise ValueError("PARS requires distinct reference rows with verified prices.")
    if not prices:
        return {"pars": 0.0 if results else 100.0, "precision_at_5": None,
                "relevance": None, "price_accuracy": None, "ndcg_at_5": None}

    expected_size = min(LIMIT, len(prices))
    returned = results[:LIMIT]
    slots = max(expected_size, len(returned))
    ranks = {}
    ideal_grades = []
    ordered_prices = sorted(prices.values(), reverse=descending)
    for position, price in enumerate(ordered_prices[:LIMIT], 1):
        ranks.setdefault(price, position)
        ideal_grades.append(LIMIT + 1 - ranks[price])

    seen = set()
    hits = correct_prices = 0
    grades = []
    for offer in returned:
        key = offer_key(offer)
        price = prices.get(key)
        if price is None or key in seen:
            grades.append(0)
            continue
        seen.add(key)
        hits += 1
        correct_prices += money(offer.get("price_rub")) == price
        grade = LIMIT + 1 - ranks[price] if price in ranks else 0
        grades.append(grade)

    relevance = hits / slots
    price_accuracy = correct_prices / slots
    n_dcg = dcg(grades) / dcg(ideal_grades)
    return {
        "pars": round(40 * relevance + 30 * price_accuracy + 30 * n_dcg, 2),
        "precision_at_5": hits / LIMIT,
        "relevance": relevance,
        "price_accuracy": price_accuracy,
        "ndcg_at_5": n_dcg,
    }


def run_synthetic():
    from sqlalchemy.orm import Session

    from backend.app.catalog import search
    from backend.app.db import Base, Document, Offer, Product, make_engine
    from backend.app.ingest import VOCAB, category, define

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    catalog = fixture["catalog"]
    by_id = {row["id"]: row for row in catalog}
    engine = make_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            cat = category(session, "Чайники электрические", "active")
            for key in ("power_w", "kettle_l"):
                name, dtype, unit, aliases = VOCAB[key]
                define(session, cat, key, name, dtype, unit, aliases)
            for index, row in enumerate(catalog, 1):
                document = Document(filename=row["filename"], path=row["filename"],
                                    file_hash=f"{index:064x}", status="done")
                product = Product(category_id=cat.id, name=row["name"], attrs=row["attributes"])
                session.add_all((document, product))
                session.flush()
                price = Decimal(row["price_rub"])
                session.add(Offer(document_id=document.id, product_id=product.id, line=row["line"],
                                  price=price, price_rub=price, currency="RUB", unit="шт", status="valid"))
            session.commit()
            cases = []
            for case in fixture["queries"]:
                reference = [by_id[key] for key in case["eligible"]]
                response = search(session, case["query"], as_of=fixture["as_of"])
                results = response["results"]
                metrics = score_pars(reference, results, descending=case.get("descending", False))
                cases.append({"id": case["id"], "query": case["query"],
                              "expected_empty": not reference, "returned": len(results),
                              "warnings": response["warnings"], **metrics})

        example = fixture["counterexample"]
        reference = [by_id[key] for key in example["eligible"]]
        results = [by_id[row["id"]] | row
                   for row in example["results"]]
        return {
            "dataset": fixture["name"],
            "as_of": fixture["as_of"],
            "mean_pars": round(mean(case["pars"] for case in cases if not case["expected_empty"]), 2),
            "queries": cases,
            "counterexample": score_pars(reference, results),
        }
    finally:
        engine.dispose()


if __name__ == "__main__":
    print(json.dumps(run_synthetic(), ensure_ascii=False, indent=2))
