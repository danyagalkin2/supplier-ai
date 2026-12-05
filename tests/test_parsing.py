"""Regressions observed in real PDFs, entirely offline."""
from pathlib import Path
import zipfile

import pytest

from backend.app.files import check_pdf
from backend.app.normalization import canonical
from backend.app.parsing import parse_page, parse_pdf
from scripts.prepare_data import extract_archive

ROOT = Path(__file__).resolve().parents[1]


def test_draw_operations_keep_price_separate_from_touching_model(tmp_path):
    path = ROOT / "data/raw/KP-0038.pdf"
    if not path.exists():
        pytest.skip("Рабочие копии PDF ещё не подготовлены")
    parsed = parse_pdf(path, tmp_path)
    last = parsed["items"][-1]
    assert last["price"] == "31358"
    assert last["model"] == "ECAM 22.110.B"
    assert last["evidence"].split(" | ")[4] == "31 358"


def test_invalid_ocr_tax_total_requires_review():
    text = (
        "Цена без НДС | НДС % | НДС, руб. | Цена с НДС | Кол-во | Сумма с НДС\n"
        "2 | Микроволновая печь Bosch FFLO20MSO 7 475.00 20% 1 495.00 3 970.00 3 26 910.00\n"
        "мощность 800 Вт, объём 20 л"
    )
    row, = parse_page(text, "Микроволновые печи", 2)
    assert row["price"] is None
    assert row["page"] == 2
    assert row["attributes"] == {"power_w": 800, "chamber_l": 20}


def test_archive_rejects_parent_path_before_extracting(tmp_path):
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("../outside.pdf", b"%PDF-")
    with pytest.raises(ValueError, match="путь"):
        extract_archive(path, tmp_path/"work")
    assert not (tmp_path/"outside.pdf").exists()


def test_docling_check_pdf_rejects_corrupt_and_canonical_uses_russian_translit(tmp_path):
    bad = tmp_path / "corrupt.pdf"
    bad.write_bytes(b"%PDF-corrupt")
    with pytest.raises(ValueError, match="PDF"):
        check_pdf(bad)
    assert canonical("Уровень шума") == "uroven_shuma"
    assert not canonical("Ширина скашивания").startswith("field_")
