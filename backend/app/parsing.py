"""Local extraction of text-layer and scanned Russian supplier quotations via Docling."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from docling_core.types.doc import ContentLayer
from docling_core.types.doc.page import TextCellUnit
from docling_parse.pdf_parser import DoclingPdfParser

PARSER_VERSION = "docling-v4"
MONEY = r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?"
CATEGORIES = {
    "чайник": ("Чайники электрические", "kettle_l"),
    "мультиварк": ("Мультиварки", "bowl_l"),
    "микроволнов": ("Микроволновые печи", "chamber_l"),
    "кофе": ("Кофемашины и кофеварки", "reservoir_l"),
    "смартфон": ("Смартфоны", None),
    "телефон": ("Смартфоны", None),
}
PRODUCT = r"(?:Чайник\b|Мультиварка\b|Микроволновая\s+печь\b|Кофемашина\b|Кофеварка\b|Смартфон\b|Телефон\b)"
BRANDS = ("Apple Bialetti Bosch Braun Bork Cuckoo Daewoo DeLonghi Electrolux Gorenje Honor Huawei Jura "
          "Kitfort Krups LG Midea Motorola Moulinex Nivona OnePlus Panasonic Philips Polaris Realme "
          "Redmond Saeco Samsung Scarlett Tecno Tefal Xiaomi Yummy").split()
_BRAND_MAP = {b.lower(): b for b in BRANDS}
_LAT_TO_CYR = str.maketrans({
    "A": "А", "a": "а", "B": "В", "C": "С", "c": "с", "E": "Е", "e": "е",
    "H": "Н", "K": "К", "k": "к", "M": "М", "m": "м", "O": "О", "o": "о",
    "P": "Р", "p": "р", "S": "С", "T": "Т", "X": "Х", "x": "х", "y": "у", "Y": "У",
})
_OCR_CYR_TO_LAT = str.maketrans({
    "А": "A", "а": "a", "В": "B", "в": "b", "Г": "R", "г": "r", "Д": "D", "д": "d",
    "Е": "E", "е": "e", "З": "3", "И": "U", "и": "u", "Й": "U", "й": "u",
    "К": "K", "к": "k", "Л": "L", "л": "l", "М": "M", "м": "m", "Н": "H", "н": "h",
    "О": "O", "о": "o", "П": "N", "п": "n", "Р": "P", "р": "p", "С": "C", "с": "c",
    "Т": "T", "т": "t", "У": "Y", "у": "y", "Х": "X", "х": "x", "і": "i", "І": "I", "ј": "j",
})
# Also support common Samsung/Panasonic OCR shapes like 'Sатsипд' -> 'Samsung' where 'д'->'g' or 'а'->'a'
_BRAND_ALIASES = {
    "samsund": "Samsung", "samsunq": "Samsung", "samsumg": "Samsung",
    "panasonuc": "Panasonic", "panasonik": "Panasonic",
    "delonqhi": "DeLonghi", "electrolvx": "Electrolux",
}


def number(raw):
    return Decimal(re.sub(r"\s+", "", raw).replace(",", "."))


def field(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m[1].strip() if m else None


def iso_date(s):
    if s:
        s = s.strip().rstrip(".,;")
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(s, fmt).date().isoformat()
            except ValueError:
                pass
    return None


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)


@lru_cache(maxsize=4)
def _converter(use_ocr: bool, scale: float = 2.0):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import OcrMode, PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    if use_ocr:
        opts = PdfPipelineOptions(
            do_ocr=True,
            do_table_structure=True,
            images_scale=scale,
            ocr_options=RapidOcrOptions(lang=["iso:ru"], mode=OcrMode.FULL_PAGE, scale=scale),
        )
    else:
        opts = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


def _has_text_layer(path: Path) -> bool:
    parser = DoclingPdfParser()
    pdf = parser.load(str(path))
    try:
        chars = 0
        for _, page in pdf.iterate_pages():
            for cell in page.iterate_cells(unit_type=TextCellUnit.CHAR):
                if cell.text.strip():
                    chars += 1
                    if chars >= 15:
                        return True
        return False
    finally:
        if hasattr(pdf, "unload"):
            pdf.unload()


def _fix_ocr_token(token: str) -> str:
    # Fix mixed Cyrillic+Latin tokens: known Brands, Model codes, or Russian words.
    lat_folded = token.translate(_OCR_CYR_TO_LAT)
    low = re.sub(r"[^a-z0-9]", "", lat_folded.lower())
    if low in _BRAND_MAP:
        return _BRAND_MAP[low]
    if low in _BRAND_ALIASES:
        return _BRAND_ALIASES[low]

    cyr_cnt = len(re.findall(r"[а-яА-ЯёЁ]", token))
    lat_cnt = len(re.findall(r"[a-zA-Z]", token))
    has_dig = bool(re.search(r"\d", token))

    # Model codes with digits + Cyrillic homoglyphs (e.g. НД935о -> HD9350, КТ-6401 -> KT-6401, FFL020мS0 -> FFL020MS0).
    if cyr_cnt and has_dig and re.fullmatch(r"[A-Za-z0-9./-]+", lat_folded):
        return re.sub(r"(?<=\d)[oO]", "0", lat_folded)

    # Mostly Latin code words with stray Cyrillic letters (e.g. Wк -> WK, SkуКettle -> SkyKettle).
    if lat_cnt >= cyr_cnt and cyr_cnt > 0 and re.fullmatch(r"[A-Za-z0-9./-]+", lat_folded):
        return lat_folded

    # Mostly Russian words with stray Latin letters (e.g. SервисПартнёр -> СервисПартнёр, Чaйник -> Чайник).
    if cyr_cnt >= 2 and lat_cnt > 0:
        cyr_folded = token.translate(_LAT_TO_CYR)
        if re.fullmatch(r"[а-яА-ЯёЁ-]+", cyr_folded):
            return cyr_folded

    return token


def _clean_ocr_text(text: str) -> str:
    text = re.sub(r"\b(?:[ОO]0[ОO0]|0[ОO][ОO0]|[ОO][ОO0]0)\b", "ООО", text)
    text = re.sub(r'\b000(?=\s*["«])', "ООО", text)
    text = re.sub(r"\b[оО]{3}\b", "ООО", text, flags=re.I)
    text = re.sub(r"\b[иИ][Пп]\b", "ИП", text)
    text = re.sub(r"\bт[дД]\b", "ТД", text)
    text = re.sub(r"\b[Ии][НнH]{2}\b", "ИНН", text)
    text = re.sub(r"\bру6\.?", "руб.", text, flags=re.I)
    text = re.sub(r"(?<=\d)\s*BT\b", " Вт", text)
    lines = []
    for line in text.splitlines():
        tokens = re.split(r"(\s+)", line)
        fixed = []
        for tok in tokens:
            if not tok or tok.isspace():
                fixed.append(tok)
            else:
                m = re.match(r'^([^\wА-Яа-яЁё]*)([\wА-Яа-яЁё./-]+)([^\wА-Яа-яЁё]*)$', tok)
                fixed.append(f"{m[1]}{_fix_ocr_token(m[2])}{m[3]}" if m else tok)
        lines.append("".join(fixed))
    # Fix Cyrillic two-letter model prefixes before digits (e.g. "Tefal ко 3711" -> "Tefal KO 3711").
    joined = "\n".join(lines)
    return re.sub(
        r"\b([а-яА-Я]{1,3})(?=\s+\d{3,4}\b)",
        lambda m: m[1].translate(_OCR_CYR_TO_LAT).upper() if m[1].lower() in {"ко", "к", "м", "н", "т", "с"} else m[0],
        joined,
    )


def _split_inline_items(text: str) -> str:
    out = []
    for line in text.splitlines():
        line = re.sub(
            r"(?<=[^\s\n])\s+(?=(?:Чайник|Мультиварка|Микроволновая\s+печь|Кофемашина|Кофеварка)\s+[А-ЯЁа-яёA-Za-z])",
            "\n",
            line,
        )
        line = re.sub(r"(?m)^(\d+[.)]?\s*\|?\s*)\n", r"\1", line)
        line = re.sub(r"(?<=₽)\s+(?=\d[\d\s]*[.,]\d{2}\s*₽\s*с\s*НДС\b)", "\n", line)
        line = re.sub(r"\s+(?=(?:ИТОГО|Всего НДС|Общая сумма)\b)", "\n", line)
        out.append(line)
    return "\n".join(out)


def _extract_text_docling_parse(path: Path, *, require_text_layer: bool = False) -> str:
    parser = DoclingPdfParser()
    pdf = parser.load(str(path))
    pages = []
    chars = 0
    try:
        for _, page in pdf.iterate_pages():
            if require_text_layer and chars < 15:
                chars += sum(bool(cell.text.strip()) for cell in page.iterate_cells(unit_type=TextCellUnit.CHAR))
            cells = [c for c in page.iterate_cells(unit_type=TextCellUnit.LINE) if c.text.strip()]
            cells.sort(key=lambda c: (-round(c.rect.r_y0, 1), c.rect.r_x0))
            lines = []
            cur_y = None
            cur_row = []
            for c in cells:
                if cur_y is None or abs(c.rect.r_y0 - cur_y) <= 3.0:
                    cur_row.append(c)
                    if cur_y is None:
                        cur_y = c.rect.r_y0
                else:
                    cur_row.sort(key=lambda x: x.rect.r_x0)
                    lines.append(" ".join(x.text.strip() for x in cur_row))
                    cur_row = [c]
                    cur_y = c.rect.r_y0
            if cur_row:
                cur_row.sort(key=lambda x: x.rect.r_x0)
                lines.append(" ".join(x.text.strip() for x in cur_row))
            pages.append("\n".join(lines))
        return "\f".join(pages) if not require_text_layer or chars >= 15 else ""
    finally:
        if hasattr(pdf, "unload"):
            pdf.unload()


def _markdown_to_lines(md: str) -> str:
    out = []
    for raw in md.splitlines():
        line = re.sub(r"^\s*#{1,6}\s+", "", raw).replace(r"\_", "_").strip()
        if not line:
            continue
        if re.fullmatch(r"\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?", line):
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            line = " | ".join(cells)
        out.append(line)
    return "\n".join(out)


def _docling_extract(path: Path, use_ocr: bool, scale: float = 2.0) -> str:
    if not use_ocr:
        return _extract_text_docling_parse(path)
    res = _converter(True, scale).convert(str(path))
    doc = res.document
    page_numbers = sorted(doc.pages.keys()) if getattr(doc, "pages", None) else [None]
    pages = []
    for pno in page_numbers:
        md = doc.export_to_markdown(
            page_no=pno,
            included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE},
        )
        cleaned = _split_inline_items(_clean_ocr_text(_markdown_to_lines(md)))
        pages.append(cleaned)
    return "\f".join(pages)


def category_for(value):
    for stem, (category, volume) in CATEGORIES.items():
        if stem in (value or "").lower():
            return category, volume
    return (value or "").strip(), None


def attributes(text, category):
    _, volume = category_for(category)
    result = {}
    patterns = [
        ("power_w", r"(\d+(?:[.,]\d+)?)\s*(кВт|Вт|BT)\b", {"квт": 1000}),
        ("pressure_bar", r"(\d+(?:[.,]\d+)?)\s*(бар)\b", {}),
        ("programs", r"(\d+)\s*(программ\w*)", {}),
    ]
    volume_key = volume or "volume_l"
    patterns.append((volume_key, r"(\d+(?:[.,]\d+)?)\s*(мл|л)\b", {"мл": Decimal("0.001")}))
    for key, pattern, factors in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            val = number(match[1]) * factors.get(match[2].lower(), 1)
            result[key] = int(val) if val == val.to_integral() else float(val)

    # Optional Russian-named attributes extracted directly from free-form text lines.
    optional_numeric = [
        ("Уровень шума", r"(?:уровень\s+шума|шум)\s*[:\-]?\s*(\d+(?:[.,]\d+)?)\s*дБ\b"),
        ("Таймер", r"таймер\w*\s*(?:на\s+)?(\d+)\s*мин\b"),
        ("Диаметр поддона", r"диаметр\w*\s+поддона\s*(\d+)\s*мм\b"),
        ("Уровни мощности", r"(\d+)\s+уровн\w*\s+мощност\w*"),
    ]
    for label, pattern in optional_numeric:
        m = re.search(pattern, text, re.I)
        if m:
            val = number(m[1])
            result.setdefault(label, int(val) if val == val.to_integral() else float(val))

    if m := re.search(r"\b(механическ\w+|электронн\w+|сенсорн\w+|инверторн\w+)\s+управлени\w*", text, re.I):
        result.setdefault("Тип управления", m[1].lower())
    if m := re.search(r"\bкорпус\s+(?:из\s+)?(пластик/нерж\.?\s*сталь|стекло/нерж\.?\s*сталь|нерж\.?\s*сталь|нержавеющ\w+\s+сталь|пластик|стекло|металл)", text, re.I):
        result.setdefault("Материал корпуса", m[1].strip())
    if m := re.search(r"\b(биокерамическ\w+|керамическ\w+|антипригарн\w+)\s+покрыти\w*", text, re.I):
        result.setdefault("Внутреннее покрытие", m[1].lower())
    elif m := re.search(r"\bвнутреннее\s+покрытие\s+([A-Za-zА-Яа-яЁё0-9-]+)", text, re.I):
        result.setdefault("Внутреннее покрытие", m[1].strip())
    return result


def simple_value(raw):
    s = raw.strip()
    match = re.fullmatch(r"([+-]?\d+(?:[.,]\d+)?)", s)
    if match:
        d = number(s)
        return int(d) if d == d.to_integral() else float(d)
    if s.lower() in ("да", "нет"):
        return s.lower() == "да"
    return s or None


def _match_brand(name: str):
    direct = field(r"\b(" + "|".join(BRANDS) + r")\b", name)
    if direct:
        return direct
    folded = name.translate(_OCR_CYR_TO_LAT)
    direct = field(r"\b(" + "|".join(BRANDS) + r")\b", folded)
    if direct:
        return direct
    for tok in re.findall(r"[A-Za-z]+", folded):
        if tok.lower() in _BRAND_ALIASES:
            return _BRAND_ALIASES[tok.lower()]
    return None


def make_item(name, block, price, currency, category, page, brand=None, model=None):
    if not brand:
        brand = _match_brand(name)
    if brand and not model:
        folded = name.translate(_OCR_CYR_TO_LAT)
        parts = re.split(r"\b" + re.escape(brand) + r"\b", folded, flags=re.I)
        if len(parts) > 1:
            candidate = parts[-1].strip()
            candidate = re.split(r"\s+(?:мощность|объ[её]м|давление|таймер|\d+\s*(?:Вт|кВт|л|мл|бар))\b", candidate, flags=re.I)[0].strip(" ,.;")
            model = candidate or None
    return {"name": name.strip(), "brand": brand, "model": model, "category": category,
            "attributes": attributes(block, category), "price": str(number(price)) if price else None,
            "currency": currency, "exchange_rate": None, "evidence": block.strip(), "page": page,
            "availability": None, "delivery_days": None}


def compact_table(path, category):
    parser = DoclingPdfParser()
    pdf = parser.load(str(path))
    items = []
    try:
        for page_no, page in pdf.iterate_pages():
            col_xs = sorted({round(pt.x, 1) for sh in page.shapes for pt in sh.points})
            price_border = next((x for x in col_xs if 320 <= x <= 380), 334.5)
            model_left = next((x for x in reversed(col_xs) if 250 <= x < price_border), 272.0)
            spans, cur = [], []
            for c in page.iterate_cells(unit_type=TextCellUnit.CHAR):
                if not cur:
                    cur = [c]
                    continue
                prev = cur[-1]
                same_y = abs(c.rect.r_y0 - prev.rect.r_y0) < 2.0
                dx = c.rect.r_x0 - prev.rect.r_x2
                split_price = (
                    model_left <= cur[0].rect.r_x0 < price_border
                    and prev.rect.r_x0 < price_border <= c.rect.r_x0
                    and c.text.isdigit()
                )
                if same_y and -0.5 <= dx <= 6.0 and not split_price:
                    cur.append(c)
                else:
                    spans.append(cur)
                    cur = [c]
            if cur:
                spans.append(cur)
            rows = {}
            for sp in spans:
                y = round(sp[0].rect.r_y0, 1)
                text = "".join(c.text for c in sp).strip()
                if text:
                    rows.setdefault(y, []).append((sp[0].rect.r_x0, text))
            for y in sorted(rows, reverse=True):
                values = [value for _, value in sorted(rows[y])]
                if len(values) != 8 or not values[0].isdigit() or values[5] != "шт":
                    continue
                _, name, brand, model, raw_price, _, availability, delivery = values
                amount = raw_price if re.fullmatch(MONEY, raw_price) else None
                item = make_item(f"{name} {brand} {model}", " | ".join(values), amount, "RUB",
                                 category, page_no, brand, model)
                days = field(r"^(\d+)\s*дн", delivery)
                item.update(availability=availability, delivery_days=int(days) if days else None)
                items.append(item)
    finally:
        if hasattr(pdf, "unload"):
            pdf.unload()
    return items


def _clean_product_title(raw_title: str) -> str:
    # When Docling merges table cell specs onto the title line, trim trailing spec clauses from the display name.
    split = re.split(
        r"\s+(?=мощность\b|объ[её]м\b|давление\b|таймер\b|управлени\w*\b|внутреннее\s+покрытие\b|"
        r"корпус\b|\d+\s*(?:Вт|кВт|л|мл|бар|уровн))",
        raw_title,
        maxsplit=1,
        flags=re.I,
    )
    return split[0].strip(" ,.;|") or raw_title.strip()


def parse_page(text, category, page):
    result = []
    start = re.compile(r"^\s*(?:\d+[.)]?\s*[|]?\s*)?(?:Наименование\s*:\s*(.+)|(" + PRODUCT + r".*))$", re.I)
    lines = text.splitlines()
    starts = [(i, m[1] or m[2]) for i, line in enumerate(lines) if (m := start.match(line)) and ":" not in (m[2] or "")[:16]]
    for index, (i, title) in enumerate(starts):
        end = starts[index+1][0] if index+1 < len(starts) else len(lines)
        block = "\n".join(lines[i:end])
        block = re.split(r"(?im)^\s*(?:Общая сумма|ИТОГО|Всего НДС|Поз\.\s*\d+|С уважением|Условия поставки|Директор:|\|\s*\|\s*\|\s*\|\s*ИТОГО)", block)[0].strip()
        price = None
        cur = None
        if re.search(r"\d[.,]\d{2}[\s|]+\d+\s*%", title):
            # The tax-inclusive column follows the tax amount. In OCR rows
            # verify unit price against line total and quantity where present.
            head, _, tail = title.partition("%")
            head_price = re.search(r"[\s|]+((?:\d{1,3} \d{3}|\d+)[.,]\d{2})[\s|]+\d+$", head.strip())
            raw_name = head[:head_price.start()].rstrip(" |").strip() if head_price else title.split("%")[0].strip()
            name = _clean_product_title(raw_name)
            amounts = re.findall(r"(?<!\d)(?:\d{1,3}(?: \d{3})+|\d+)[.,]\d{2}", tail)
            if len(amounts) >= 2:
                price, cur = amounts[1], "RUB"
            if i+1 < end and not re.search(r"[а-яё]{3,}", lines[i+1], re.I) and not re.match(r"^\s*\d+\s*[.|)]", lines[i+1]):
                name += " " + lines[i+1].strip()
            suggested_price = None
            suggested_reason = None
            arithmetic_mismatch = False
            if head_price and price:
                before_tax = number(head_price[1])
                tax = number(amounts[0])
                vat_calc = (before_tax + tax).quantize(Decimal("0.01"))
                if abs(before_tax + tax - number(price)) > Decimal("0.02"):
                    arithmetic_mismatch = True
                    price = None
                    if len(amounts) == 3:
                        qty_match = re.search(re.escape(amounts[1]) + r"[\s|]+(\d+)\.?[\s|]+" + re.escape(amounts[2]) + r"\s*\|?$", tail.strip())
                        if qty_match and int(qty_match[1]) > 0 and vat_calc * int(qty_match[1]) == number(amounts[2]):
                            suggested_price = str(vat_calc)
                            suggested_reason = f"По НДС ({before_tax} + {tax}) и итогу ({amounts[2]} / {qty_match[1]})"
                    if not suggested_price:
                        suggested_price = str(vat_calc)
                        suggested_reason = f"По сумме с НДС ({before_tax} + {tax})"
                elif len(amounts) == 3:
                    qty_match = re.search(re.escape(amounts[1]) + r"[\s|]+(\d+)\.?[\s|]+" + re.escape(amounts[2]) + r"\s*\|?$", tail.strip())
                    if qty_match and number(price) * int(qty_match[1]) != number(amounts[2]):
                        arithmetic_mismatch = True
                        qty_val = int(qty_match[1])
                        total_val = number(amounts[2])
                        price = None
                        if qty_val > 0 and (total_val / qty_val).quantize(Decimal("0.01")) * qty_val == total_val:
                            unit_calc = (total_val / qty_val).quantize(Decimal("0.01"))
                            suggested_price = str(unit_calc)
                            suggested_reason = f"По итогу и количеству ({amounts[2]} / {qty_val})"
        else:
            suggested_price = None
            suggested_reason = None
            arithmetic_mismatch = False
            name = _clean_product_title(title.strip())
            m = re.search(r"(?:Цена(?:\s+с\s+НДС)?|Стоимость)\s*:\s*(" + MONEY + r")\s*(руб|₽|USD|EUR|RUB|\$|€)", block, re.I)
            if not m:
                m = re.search(r"(?m)^\s*(" + MONEY + r")\s*(₽|[РP2])\s*[×xх]", block, re.I)
            if not m:
                m = re.search(r"(" + MONEY + r")\s*(₽)\s*[×xх]", block, re.I)
            if m:
                price, cur = m[1], {"usd": "USD", "$": "USD", "eur": "EUR", "€": "EUR"}.get(m[2].lower(), "RUB")
        item_category = category or category_for(name)[0]
        row = make_item(name, block, price, cur, item_category, page, field(r"^\s*Бренд:\s*(.+)", block), field(r"^\s*Модель:\s*(.+)", block))
        if arithmetic_mismatch:
            row["arithmetic_mismatch"] = True
            row["validation_error"] = "Цена расходится с НДС или суммой и количеством"
        if suggested_price:
            row["suggested_price"] = suggested_price
            row["suggested_reason"] = suggested_reason
        # Parse named attributes even when the uploaded category is new.
        for parts in re.findall(r"(?im)^\s*Характеристики:\s*(.+)$", block):
            for entry in parts.split(";"):
                if ":" not in entry:
                    continue
                label, raw = map(str.strip, entry.split(":", 1))
                if attributes(raw, item_category) and label.casefold() in {"мощность", "объём", "объем", "объём чаши", "вместимость чаши", "давление"}:
                    row["attributes"].update(attributes(raw, item_category))
                else:
                    row["attributes"][label] = simple_value(raw)
        qty = field(r"(?:Кол-во:\s*|количество\s+)(\d+)", block)
        total = field(r"(?:Сумма:\s*|итого\s+)(" + MONEY + r")\s*руб", block)
        if qty and total and price and number(price) * int(qty) != number(total):
            row.update(price=None, arithmetic_mismatch=True, validation_error="Сумма строки расходится с ценой и количеством")
            if int(qty) > 0:
                unit_calc = (number(total) / int(qty)).quantize(Decimal("0.01"))
                if unit_calc * int(qty) == number(total):
                    row["suggested_price"] = str(unit_calc)
                    row["suggested_reason"] = f"По сумме и количеству ({total} / {qty})"
        result.append(row)
    return result


def _extract_items_from_text(text, path, ocr, category):
    if not ocr and re.search(r"Цена,\s*руб\s*\|?\s*Ед\.\s*\|?\s*Наличие", text):
        return compact_table(path, category)
    items = []
    for page, section in enumerate(text.split("\f"), 1):
        items.extend(parse_page(section, category, page))
    return items


def extract_supplier(text):
    # Horizontal whitespace is intentional: an empty label must not capture ИНН on the next line.
    candidates = []
    for match in re.finditer(r"(?im)^[ \t]*Поставщик[ \t]*:[ \t]*\|?[ \t]*([^|\n\r]*)", text):
        candidates.append(match.group(1).strip())
    candidates.extend(re.findall(r"(?im)^[ \t]*((?:ООО|ИП|АО|ПАО|ЗАО|ОАО|НАО)\b[^|\n\r]*)", text))
    for candidate in candidates:
        candidate = re.split(r"\b(?:ИНН|КПП|ОГРН)\b", candidate, maxsplit=1, flags=re.I)[0].strip(" ,;:|-")
        if candidate and re.search(r"[а-яa-z]", candidate, re.I) and not re.fullmatch(r"(?:ООО|ИП|АО|ПАО|ЗАО|ОАО|НАО)", candidate, re.I):
            return candidate
    return None


def parse_pdf(path, cache_dir=None):
    path = Path(path)
    identity = hashlib.sha256(path.read_bytes()).hexdigest()
    saved = Path(cache_dir) / "parsed" / f"{identity}.{PARSER_VERSION}.json" if cache_dir else None
    if saved and saved.exists():
        return json.loads(saved.read_text(encoding="utf8"))

    ocr = not _has_text_layer(path)
    if ocr:
        cache = Path(cache_dir) / "ocr" / f"{identity}.{PARSER_VERSION}.txt" if cache_dir else None
        if cache and cache.exists():
            text = cache.read_text(encoding="utf8")
        else:
            text = _docling_extract(path, use_ocr=True, scale=2.0)
            if cache:
                atomic_write(cache, text)
    else:
        text = _docling_extract(path, use_ocr=False)

    is_offer = re.search(r"предложени[еяй]|поставщик\s*:", text, re.I)
    doc_type = "offer" if is_offer else ("other" if re.search("инструкция|руководство по", text, re.I) else "unknown")
    declared = field(r"(?:Категория|Предмет)\s*:\s*([^\n(|]+)", text)
    category = category_for(declared)[0] if declared else next((v[0] for k, v in CATEGORIES.items() if k in text.lower()), None)
    supplier = extract_supplier(text)
    inn = field(r"ИНН\s*:?\s*\|?\s*(\d{12}|\d{10})\b", text) or field(r"^\s*(\d{12}|\d{10})\s*[·:|]", text)
    date_str = iso_date(field(r"(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})", text))
    valid_until = iso_date(
        field(r"(?:Действительно\s+до|Срок\s+действия[^:\n]*:\s*до)\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})", text)
    )
    validity = field(r"(?:действительно|действует|действия предложения:?)\s*(?:в\s+течение\s+)?(\d{1,4})\s+(?:календарн\w+\s+|рабоч\w+\s+)?дн", text)
    if date_str and validity and len(validity) <= 4 and not valid_until:
        valid_until = (date.fromisoformat(date_str) + timedelta(days=int(validity))).isoformat()

    items = _extract_items_from_text(text, path, ocr, category) if doc_type == "offer" else []

    # Targeted second OCR pass at scale=3.0 only when arithmetic mismatch or empty extraction occurred on a scan.
    if ocr and doc_type == "offer" and (not items or any(it.get("arithmetic_mismatch") for it in items)):
        hi_text = _docling_extract(path, use_ocr=True, scale=3.0)
        hi_items = _extract_items_from_text(hi_text, path, ocr, category)
        if not items and hi_items:
            text, items = hi_text, hi_items
            if cache_dir:
                atomic_write(Path(cache_dir) / "ocr" / f"{identity}.{PARSER_VERSION}.txt", text)
        elif hi_items:
            for idx, it in enumerate(items):
                if not it.get("arithmetic_mismatch"):
                    continue
                cand = hi_items[idx] if idx < len(hi_items) else next(
                    (h for h in hi_items if it.get("model") and h.get("model") == it.get("model")), None
                )
                if cand and cand.get("price") and not cand.get("arithmetic_mismatch"):
                    items[idx] = {**cand, "rescued_by_hires": True}
    for item in items:
        cur = item["currency"]
        if cur and cur != "RUB":
            rate = field(r"Курс\s+" + cur + r"\s*[:=]\s*(\d+(?:[.,]\d+)?)", text)
            item["exchange_rate"] = str(number(rate)) if rate else None
        if item["delivery_days"] is None:
            days = field(r"(?:Срок поставки\s*[—:-]|Условия поставки:\s*в течение)\s*(\d+)\s+(?:рабочих\s+)?дн", text)
            item["delivery_days"] = int(days) if days else None
    result = {"document_type": doc_type, "supplier": supplier, "inn": inn,
              "city": field(r"\bг\.\s*([^,|\n]+)", text), "document_date": date_str,
              "valid_until": valid_until, "text": text, "items": items, "ocr": ocr,
              "parser_version": PARSER_VERSION, "hash": identity}
    if saved:
        atomic_write(saved, json.dumps(result, ensure_ascii=False))
    return result
