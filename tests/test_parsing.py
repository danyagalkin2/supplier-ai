"""Regressions observed in real PDFs, entirely offline."""
from pathlib import Path
import zipfile

import pytest

from backend.app.files import check_pdf
from backend.app.normalization import canonical
from backend.app.parsing import _clean_ocr_text, _split_inline_items, extract_supplier, parse_page, parse_pdf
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
    assert row["arithmetic_mismatch"] is True
    assert row["suggested_price"] == "8970.00"
    assert "7475.00" in row["suggested_reason"]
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


def test_ocr_homoglyphs_and_inline_paragraph_splitting():
    cleaned = _clean_ocr_text('000 "SервисПартнёр"\nЧaйник элeктрический Вгаип Wк 7210\nЧайник электрический Вогк К800')
    assert 'ООО "СервисПартнёр"' in cleaned
    assert 'Чайник электрический Braun' in cleaned
    assert 'Чайник электрический Bork K800' in cleaned

    inline = _split_inline_items(
        'ООО "Тест" Чайники электрические Чайник электрический Philips HD9350 '
        'мощность 2200 Вт 3 420.00 ₽ × 3 = 10 260.00 ₽ '
        'Чайник электрический Electrolux EWA 7800 мощность 2400 Вт 2 990.00 ₽ × 3 = 8 970.00 ₽'
    )
    rows = parse_page(inline, "Чайники электрические", 1)
    assert len(rows) == 2
    assert [(r["brand"], r["price"]) for r in rows] == [("Philips", "3420.00"), ("Electrolux", "2990.00")]


def test_supplier_does_not_capture_inn_from_next_line():
    assert extract_supplier("Поставщик: \nИНН: 1234567890\nАО «Пример»\n") == "АО «Пример»"
    assert extract_supplier("Поставщик: ИНН 1234567890\n") is None
    assert extract_supplier("Поставщик: ООО «Тест» ИНН 1234567890") == "ООО «Тест»"
    assert extract_supplier("ПАО «Компания»\nИНН: 1234567890") == "ПАО «Компания»"


def test_mismatch_explains_why_price_needs_review():
    row, = parse_page("2 | Микроволновая печь Bosch FFLO20MSO 7 475.00 20% 1 495.00 3 970.00 3 26 910.00", None, 1)
    assert "расходится" in row["validation_error"]
    assert row["suggested_price"] == "8970.00"
