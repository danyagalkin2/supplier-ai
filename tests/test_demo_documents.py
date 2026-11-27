"""Replay the seven presentation PDFs in an isolated local database."""
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app import ingest
from backend.app.catalog import search
from backend.app.db import Base, Candidate, Document, Offer, Product, Review
from backend.app.review import candidate_decision, category_decision, review_decision

FILES = Path(__file__).resolve().parents[1] / "demo/synthetic_documents"


class Decision(SimpleNamespace):
    action = "approve"
    name = key = dtype = unit = None
    price = currency = exchange_rate = supplier = None

    def model_dump(self, **options):
        return {"action": self.action, **vars(self)}


def test_synthetic_presentation_pdf_workflow(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA", tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for cat_name, keys in [("Чайники электрические", ["kettle_l", "power_w"]),
                               ("Мультиварки", ["bowl_l", "power_w"])]:
            cat = ingest.category(session, cat_name, "active")
            for key in keys:
                name, dtype, unit, aliases = ingest.VOCAB[key]
                ingest.define(session, cat, key, name, dtype, unit, aliases)
        session.commit()
        docs = {}
        for path in sorted(FILES.glob("*.pdf")):
            row, is_new = ingest.register(session, path, path.name)
            assert is_new
            session.commit()
            ingest.process(session, row.id)
            docs[path.name[0]] = row.id

        assert set(docs) == set("ABCDEFG")
        assert session.query(Offer).filter_by(document_id=docs["A"]).count() == 2
        assert session.get(Document, docs["G"]).kind == "other"
        assert session.query(Offer).filter_by(document_id=docs["G"]).count() == 0
        noise = session.scalar(select(Candidate).where(Candidate.document_id == docs["B"]))
        assert noise.value == "45 дБ"
        query = "Чайники электрические, уровень шума не выше 45 дБ"
        assert not search(session, query)["results"]
        candidate_decision(session, noise.id, Decision(key="noise_db"))
        session.commit()
        assert search(session, query)["results"][0]["model"] == "Quiet-45"

        cooker = search(session, "Мультиварки, объем чаши 6 л, мощность 800 Вт")
        assert [r["model"] for r in cooker["results"]] == ["Cup-6"]
        assert not session.scalar(select(Candidate).where(Candidate.document_id == docs["C"]))

        width = session.scalar(select(Candidate).where(Candidate.document_id == docs["D"]))
        cat_id = session.get(Product, width.product_id).category_id
        assert not search(session, "Роботизированные газонокосилки")["results"]
        category_decision(session, cat_id, Decision())
        candidate_decision(session, width.id, Decision(key="width_cm"))
        session.commit()
        mower = search(session, "Роботизированные газонокосилки, ширина скашивания 40 см")
        assert [r["model"] for r in mower["results"]] == ["R-40"]
        foreign = search(session, "Чайники, цена 14250 рублей")["results"][0]
        assert foreign["currency"] == "USD" and foreign["price_rub"] == "14250.00"

        review = session.scalar(select(Review).where(Review.document_id == docs["F"]))
        assert not search(session, "Чайники, цена 3100 рублей")["results"]
        review_decision(session, review.id, Decision(price="3100", currency="RUB"))
        session.commit()
        assert search(session, "Чайники, цена 3100 рублей")["results"][0]["model"] == "K-Plus"
    engine.dispose()
