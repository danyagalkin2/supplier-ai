"""Local extraction of text-layer and scanned Russian supplier quotations."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal

PARSER_VERSION = "poppler-mupdf-ocr-v6"
MONEY = r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?"
CATEGORIES = {
    "чайник": ("Чайники электрические", "kettle_l"),
    "мультиварк": ("Мультиварки", "bowl_l"),
    "микроволнов": ("Микроволновые печи", "chamber_l"),
    "кофе": ("Кофемашины и кофеварки", "reservoir_l"),
}
PRODUCT = r"(?:Чайник\b|Мультиварка\b|Микроволновая\s+печь\b|Кофемашина\b|Кофеварка\b)"
BRANDS = ("Bialetti Bosch Braun Bork Cuckoo Daewoo DeLonghi Electrolux Gorenje Jura Kitfort Krups LG "
          "Midea Moulinex Nivona Panasonic Philips Polaris Redmond Saeco Samsung Scarlett Tefal Xiaomi Yummy").split()


def number(raw):
    return Decimal(re.sub(r"\s+", "", raw).replace(",", "."))


def field(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m[1].strip() if m else None


def iso_date(s):
    if s:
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


def pdf_text(path, mode):
    return subprocess.run(["pdftotext", "-l", "50", mode, str(path.resolve()), "-"],
                          capture_output=True, check=True, timeout=35).stdout.decode()


def recognize(path):
    import pymupdf
    with pymupdf.open(path) as doc:
        longest = max(max(page.rect.width, page.rect.height) for page in doc)
    # Standard A4 at 220 DPI. Keep very large accepted pages within 2600 pixels.
    dpi = min(220, max(1, int(2600 * 72 / longest)))
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["pdftoppm", "-r", str(dpi), "-png", "-gray", "-l", "10",
                        str(path.resolve()), tmp + "/page"], check=True, capture_output=True, timeout=70)
        return "\f".join(subprocess.run(
            ["tesseract", str(page), "stdout", "-l", "rus+eng", "--psm", "6"],
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            capture_output=True, check=True, timeout=60).stdout.decode()
            for page in sorted(Path(tmp).glob("page-*.png")))


def category_for(value):
    for stem, (category, volume) in CATEGORIES.items():
        if stem in value.lower():
            return category, volume
    return value.strip(), None


def attributes(text, category):
    _, volume = category_for(category)
    result = {}
    patterns = [
        ("power_w", r"(\d+(?:[.,]\d+)?)\s*(кВт|Вт|BT)\b", {"квт": 1000}),
        ("pressure_bar", r"(\d+(?:[.,]\d+)?)\s*(бар)\b", {}),
        ("programs", r"(\d+)\s*(программ\w*)", {}),
    ]
    if volume:
        patterns.append((volume, r"(\d+(?:[.,]\d+)?)\s*(мл|л)\b", {"мл": Decimal("0.001")}))
    for key, pattern, factors in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            val = number(match[1]) * factors.get(match[2].lower(), 1)
            result[key] = int(val) if val == val.to_integral() else float(val)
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


def make_item(name, block, price, currency, category, page, brand=None, model=None):
    if not brand:
        brand = field(r"\b(" + "|".join(BRANDS) + r")\b", name)
    if brand and not model:
        model = re.split(r"\b" + re.escape(brand) + r"\b", name, flags=re.I)[-1].strip() or None
    return {"name": name.strip(), "brand": brand, "model": model, "category": category,
            "attributes": attributes(block, category), "price": str(number(price)) if price else None,
            "currency": currency, "exchange_rate": None, "evidence": block.strip(), "page": page,
            "availability": None, "delivery_days": None}


def compact_table(path, category):
    import pymupdf
    items = []
    with pymupdf.open(path) as doc:
        for page in doc:
            lines = {}
            for span in page.get_texttrace():
                chars = span["chars"]
                if chars:
                    x, y = chars[0][2]
                    lines.setdefault(round(y, 1), []).append((x, "".join(chr(c[0]) for c in chars)))
            for cells in lines.values():
                values = [value for _, value in sorted(cells)]
                if len(values) != 8 or not values[0].isdigit() or values[5] != "шт":
                    continue
                _, name, brand, model, raw_price, _, availability, delivery = values
                amount = raw_price if re.fullmatch(MONEY, raw_price) else None
                item = make_item(f"{name} {brand} {model}", " | ".join(values), amount, "RUB",
                                 category, page.number+1, brand, model)
                days = field(r"^(\d+)\s*дн", delivery)
                item.update(availability=availability, delivery_days=int(days) if days else None)
                items.append(item)
    return items


def parse_page(text, category, page):
    result = []
    start = re.compile(r"^\s*(?:\d+[.)]?\s*[|]?\s*)?(?:Наименование\s*:\s*(.+)|(" + PRODUCT + r".*))$", re.I)
    lines = text.splitlines()
    starts = [(i, m[1] or m[2]) for i, line in enumerate(lines) if (m := start.match(line)) and ":" not in (m[2] or "")[:16]]
    for index, (i, title) in enumerate(starts):
        end = starts[index+1][0] if index+1 < len(starts) else len(lines)
        block = "\n".join(lines[i:end])
        block = re.split(r"(?im)^\s*(?:Общая сумма|ИТОГО|Всего НДС|Поз\.\s*\d+|С уважением|Условия поставки|Директор:)", block)[0].strip()
        price = None
        cur = None
        if re.search(r"\d[.,]\d{2}\s+\d+\s*%", title):
            # The tax-inclusive column follows the tax amount. In OCR rows
            # verify unit price against line total and quantity where present.
            head, _, tail = title.partition("%")
            head_price = re.search(r"\s+((?:\d{1,3} \d{3}|\d+)[.,]\d{2})\s+\d+$", head.strip())
            name = head[:head_price.start()].strip() if head_price else title.split("%")[0].strip()
            amounts = re.findall(r"(?<!\d)(?:\d{1,3}(?: \d{3})+|\d+)[.,]\d{2}", tail)
            if len(amounts) >= 2:
                price, cur = amounts[1], "RUB"
            if i+1 < end and not re.search(r"[а-яё]{3,}", lines[i+1], re.I):
                name += " " + lines[i+1].strip()
            if head_price and price:
                before_tax = number(head_price[1])
                tax = number(amounts[0])
                if abs(before_tax + tax - number(price)) > Decimal("0.02"):
                    price = None
                elif len(amounts) == 3:
                    qty_match = re.search(re.escape(amounts[1]) + r"\s+(\d+)\.?\s+" + re.escape(amounts[2]) + r"$", tail.strip())
                    if qty_match and number(price) * int(qty_match[1]) != number(amounts[2]):
                        price = None
        else:
            name = title.strip()
            m = re.search(r"(?:Цена(?:\s+с\s+НДС)?|Стоимость)\s*:\s*(" + MONEY + r")\s*(руб|₽|USD|EUR|RUB|\$|€)", block, re.I)
            if not m:
                m = re.search(r"(?m)^\s*(" + MONEY + r")\s*(₽|[РP2])\s*[×xх]", block, re.I)
            if m:
                price, cur = m[1], {"usd": "USD", "$": "USD", "eur": "EUR", "€": "EUR"}.get(m[2].lower(), "RUB")
        item_category = category or category_for(name)[0]
        row = make_item(name, block, price, cur, item_category, page, field(r"^\s*Бренд:\s*(.+)", block), field(r"^\s*Модель:\s*(.+)", block))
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
            row.update(price=None, validation_error="Сумма строки расходится с ценой и количеством")
        result.append(row)
    return result


def parse_pdf(path, cache_dir=None):
    path = Path(path)
    identity = hashlib.sha256(path.read_bytes()).hexdigest()
    saved = Path(cache_dir) / "parsed" / f"{identity}.{PARSER_VERSION}.json" if cache_dir else None
    if saved and saved.exists():
        return json.loads(saved.read_text(encoding="utf8"))
    text = pdf_text(path, "-layout")
    ocr = not text.strip()
    if ocr:
        cache = Path(cache_dir) / "ocr" / (identity + ".txt") if cache_dir else None
        if cache and cache.exists():
            text = cache.read_text(encoding="utf8")
        else:
            text = recognize(path)
            if cache:
                atomic_write(cache, text)
    is_offer = re.search(r"предложени[еяй]|поставщик\s*:", text, re.I)
    doc_type = "offer" if is_offer else ("other" if re.search("инструкция|руководство по", text, re.I) else "unknown")
    declared = field(r"(?:Категория|Предмет)\s*:\s*([^\n(]+)", text)
    category = category_for(declared)[0] if declared else next((v[0] for k,v in CATEGORIES.items() if k in text.lower()), None)
    supplier = field(r"Поставщик:\s*([^|\n]+)", text) or field(r"^\s*((?:ООО|ИП)\s+[^|\n]+)", text)
    inn = field(r"ИНН\s*:?\s*(\d{12}|\d{10})\b", text) or field(r"^\s*(\d{12}|\d{10})\s*[·:]", text)
    date_str = iso_date(field(r"(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})", text))
    valid_until = iso_date(field(r"Действительно до:\s*(\S+)", text))
    validity = field(r"(?:действительно|действия предложения:)\s+(\d+)\s+(?:календарных\s+)?дн", text)
    if date_str and validity and len(validity) <= 4 and not valid_until:
        valid_until = (date.fromisoformat(date_str) + timedelta(days=int(validity))).isoformat()
    items = []
    if doc_type == "offer":
        if not ocr and re.search(r"Цена, руб\s+Ед\.\s+Наличие", text):
            items = compact_table(path, category)
        else:
            for page, section in enumerate(text.split("\f"), 1):
                items.extend(parse_page(section, category, page))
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
