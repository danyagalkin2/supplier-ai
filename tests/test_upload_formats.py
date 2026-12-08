import io
import struct
import zipfile
import zlib
from email.message import EmailMessage
from pathlib import Path

import pymupdf
import pytest
from docx import Document as WordDocument
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app import files, ingest
from backend.app.db import Base, Offer
from backend.app.llm import LLMClient


def word_bytes():
    word = WordDocument()
    word.add_paragraph("Коммерческое предложение")
    row = word.add_table(rows=1, cols=2).rows[0]
    row.cells[0].text = "Смартфон"
    row.cells[1].text = "10 000 руб."
    out = io.BytesIO()
    word.save(out)
    return out.getvalue()


def stored_rar(name, data):
    def header(kind, flags, payload):
        body = struct.pack("<BHH", kind, flags, 7 + len(payload)) + payload
        return struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body

    entry = struct.pack("<IIBIIBBHI", len(data), len(data), 2, zlib.crc32(data),
                        0, 20, 0x30, len(name), 0x20)
    return (b"Rar!\x1a\x07\x00" + header(0x73, 0, bytes(6))
            + header(0x74, 0x8000, entry + name) + data + header(0x7B, 0, b""))


@pytest.mark.parametrize("archive_type", [None, "zip", "rar"])
def test_upload_word_preserves_original_and_creates_readable_preview(tmp_path, monkeypatch, archive_type):
    monkeypatch.setattr(files, "DATA", tmp_path)
    raw = word_bytes()
    if archive_type == "zip":
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Документ.docx", raw)
        name, body = "source.zip", buffer.getvalue()
    elif archive_type == "rar":
        name, body = "source.rar", stored_rar(b"folder/offer.docx", raw)
    else:
        name, body = "Документ.docx", raw

    [(filename, preview)] = files.store_upload(name, body)
    assert filename.endswith(".docx")
    assert preview.with_suffix(".docx").read_bytes() == raw
    with pymupdf.open(preview) as pdf:
        assert "Смартфон" in pdf[0].get_text()
        assert "10 000 руб." in pdf[0].get_text()
    db = create_engine("sqlite://")
    Base.metadata.create_all(db)
    with Session(db) as session:
        first, fresh = ingest.register(session, preview, filename)
        duplicate, new = ingest.register(session, preview, filename)
        assert fresh and not new and first.id == duplicate.id


def test_email_with_docx_attachment(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "DATA", tmp_path)
    message = EmailMessage()
    message["Subject"] = "Коммерческое предложение"
    message.set_content("Поставщик ООО Тест")
    message.add_attachment(word_bytes(), maintype="application", subtype="octet-stream", filename="offer.docx")
    raw = message.as_bytes()
    [(_, preview)] = files.store_upload("offer.eml", raw)
    assert preview.with_suffix(".eml").read_bytes() == raw
    with pymupdf.open(preview) as pdf:
        assert "Поставщик ООО Тест" in pdf[0].get_text()
        assert "10 000 руб." in pdf[1].get_text()


def test_non_quotation_with_item_is_rejected():
    db = create_engine("sqlite://")
    Base.metadata.create_all(db)
    path = Path("demo/synthetic_documents/A-multiple.pdf")
    with Session(db) as session:
        document, _ = ingest.register(session, path, path.name)
        session.commit()
        ingest.process(session, document.id, offline_seed=True, prepared={
            "document_type": "other", "supplier": "ООО Тест", "text": "Смартфон 1000 руб.",
            "items": [{"name": "Смартфон", "category": "Смартфоны", "price": "1000", "currency": "RUB",
                       "attributes": {}, "evidence": "Смартфон 1000 руб."}],
        })
        assert document.status == "rejected"
        assert session.query(Offer).count() == 0


def test_query_can_retry_with_previous_reservation_intact(tmp_path):
    client = LLMClient(tmp_path / "ledger.sqlite3", config={"POLZA_API_KEY": "test"})
    first, _ = client._reserve("same query", "test", "query", 100)
    client._finish(first, "unknown", held=100)
    retry, _ = client._reserve("same query", "test", "query", 100)
    assert retry != first
    client._finish(retry, "cached", cost=20, data={"results": []})
    assert client.status()["reserved_usd"] == "0.0000001"
    assert client.status()["spent_usd"] == "0.00000002"
    assert client._reserve("same query", "test", "query", 100) == (None, {"results": []})
