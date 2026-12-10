from collections import defaultdict
from decimal import Decimal
import json

from sqlalchemy.orm import Session

from backend.app.catalog import search
from backend.app.db import Base, Category, Document, Offer, Product, Supplier, make_engine
from backend.app.ingest import define
from evaluation.benchmark import EVALUATION, ranked_reference, score


def test_excel_phone_queries_return_the_reference_positions():
    fixture = json.loads((EVALUATION / "datasets/queries.json").read_text(encoding="utf-8"))
    grouped = defaultdict(dict)
    illustrations = {
        "Q2": {"battery_mah": 5500, "camera_mp": 50},
        "Q3": {"storage_gb": 512},
        "Q4": {"warranty_months": 12},
        "Q5": {"oled": True},
    }
    for query in fixture["queries"]:
        for rank, alternatives in enumerate(query["expected"], 1):
            for row in alternatives:
                key = row["name"], row["price_rub"]
                offer = grouped[row["document"]].setdefault(key, {"attrs": {}, "rank": rank})
                offer["attrs"].update(illustrations.get(query["id"], {}))

    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        category = Category(name="Смартфоны", key="smartphones", aliases=["телефон", "смартфон"], status="active")
        session.add(category)
        session.flush()
        for key, name, dtype, unit, aliases in [
            ("battery_mah", "Аккумулятор", "integer", "мАч", ["аккумулятор", "аккумулятором"]),
            ("camera_mp", "Камера", "integer", "МП", ["камера", "камерой"]),
            ("storage_gb", "Встроенная память", "integer", "ГБ", ["встроенной памяти"]),
            ("warranty_months", "Гарантия", "integer", "мес", ["гарантией", "гарантия"]),
            ("oled", "OLED", "boolean", None, ["OLED экран", "OLED"]),
        ]:
            define(session, category, key, name, dtype, unit, aliases)

        date_by_document = {
            "КП_0002": "2026-11-25", "КП_0003": "2026-11-27", "КП_0004": "2026-11-22",
            "КП_0005": "2026-11-25", "КП_0006": "2026-11-26", "КП_0007": "2026-11-27",
            "КП_0010": "2026-11-26", "КП_0011": "2026-11-27", "КП_0012": "2026-11-26",
            "КП_0013": "2026-11-25", "КП_0014": "2026-11-25", "КП_0017": "2026-11-26",
            "КП_0018": "2026-11-26", "КП_0019": "2026-11-25", "КП_0020": "2026-11-24",
            "КП_0022": "2026-11-25",
        }
        for doc_index, (doc_code, items) in enumerate(sorted(grouped.items()), 1):
            supplier = Supplier(identity=doc_code, name=f"Учебный поставщик {doc_code}")
            session.add(supplier)
            session.flush()
            document = Document(filename=f"{doc_code}_ДЕМО_смартфоны.pdf", file_hash=f"{doc_index:064x}",
                                path=f"{doc_code}.pdf", supplier_id=supplier.id,
                                date=date_by_document[doc_code], kind="offer", status="done")
            session.add(document)
            session.flush()
            for line, ((name, price), offer_data) in enumerate(items.items(), 1):
                brand = "Apple" if name.startswith("iPhone") else name.split()[0]
                product = Product(category_id=category.id, name=name, brand=brand, model=name,
                                  attrs=offer_data["attrs"])
                session.add(product)
                session.flush()
                session.add(Offer(document_id=document.id, product_id=product.id, line=line,
                                  price=Decimal(price), currency="RUB", price_rub=Decimal(price), unit="шт",
                                  status="valid", evidence=f"{name}: {price} руб.", page=1))
        session.commit()

        for query in fixture["queries"]:
            found = search(session, query["query"])
            assert not found["warnings"], (query["id"], found["warnings"])
            expected = ranked_reference(query["expected"])
            result = score(expected, found["results"])
            assert result["points"] == 5, (query["id"], result["positions"])

    engine.dispose()
