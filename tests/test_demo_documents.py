"""Replay the seven presentation PDFs in an isolated local database."""
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.app import ingest
from backend.app.catalog import search
from backend.app.db import Attribute, Base, Candidate, Category, Document, Notification, Offer, Product, Review
from backend.app.review import attribute_decision, category_decision, review_decision

FILES = Path(__file__).resolve().parents[1] / "demo/synthetic_documents"


class Decision(SimpleNamespace):
    action = "approve"
    name = key = dtype = unit = evidence = None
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
            ingest.process(session, row.id, offline_seed=True)
            docs[path.name[0]] = row.id

        assert set(docs) == set("ABCDEFG")
        assert session.query(Offer).filter_by(document_id=docs["A"]).count() == 2
        assert session.get(Document, docs["G"]).kind == "other"
        assert session.query(Offer).filter_by(document_id=docs["G"]).count() == 0

        # New non-critical attribute from B-attribute.pdf is auto-accepted with Russian name and notification.
        assert not session.scalar(select(Candidate).where(Candidate.document_id == docs["B"]))
        noise_note = session.scalar(select(Notification).where(Notification.document_id == docs["B"], Notification.kind == "attribute_added"))
        assert noise_note is None
        noise_attr = session.scalar(select(Attribute).where(Attribute.name == "Уровень шума"))
        assert noise_attr.name == "Уровень шума"
        assert noise_attr.unit == "дБ"
        assert not noise_attr.key.startswith("field_")
        query = "Чайники электрические, уровень шума не выше 45 дБ"
        res_b = search(session, query)["results"]
        assert res_b[0]["model"] == "Quiet-45"
        assert res_b[0]["attribute_labels"][noise_attr.key] == "Уровень шума, дБ"

        cooker = search(session, "Мультиварки, объем чаши 6 л, мощность 800 Вт")
        assert [r["model"] for r in cooker["results"]] == ["Cup-6"]
        assert not session.scalar(select(Candidate).where(Candidate.document_id == docs["C"]))

        # New category and attribute from D-category.pdf are auto-accepted and editable via notifications.
        assert not session.scalar(select(Candidate).where(Candidate.document_id == docs["D"]))
        cat_note = session.scalar(select(Notification).where(Notification.document_id == docs["D"], Notification.kind == "category_added"))
        assert cat_note is None
        mower_cat = session.scalar(select(Category).where(Category.name == "Роботизированные газонокосилки"))
        assert mower_cat.status == "active"
        mower = search(session, "Роботизированные газонокосилки, ширина скашивания 40 см")
        assert [r["model"] for r in mower["results"]] == ["R-40"]

        # User can rename auto-accepted category or edit attribute afterward.
        category_decision(session, mower_cat.id, Decision(action="rename", name="Газонокосилки-роботы"))
        session.commit()
        assert search(session, "Газонокосилки-роботы, ширина скашивания 40 см")["results"][0]["model"] == "R-40"

        foreign = search(session, "Чайники, цена 14250 рублей")["results"][0]
        assert foreign["currency"] == "USD" and foreign["price_rub"] == "14250.00"

        # Critical missing price still goes to manual Review queue.
        review = session.scalar(select(Review).where(Review.document_id == docs["F"]))
        assert not search(session, "Чайники, цена 3100 рублей")["results"]
        review_decision(session, review.id, Decision(price="3100", currency="RUB"))
        session.commit()
        assert search(session, "Чайники, цена 3100 рублей")["results"][0]["model"] == "K-Plus"

        # Attribute edit works on active category.
        attribute_decision(session, mower_cat.id, next(iter(mower["results"][0]["attributes"])),
                           Decision(action="rename", name="Ширина захвата", dtype="number", unit="см"))
        session.commit()
        assert search(session, "Газонокосилки-роботы, ширина захвата 40 см")["results"][0]["model"] == "R-40"
    engine.dispose()
