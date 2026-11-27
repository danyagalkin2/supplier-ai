"""Create synthetic smartphone quotations reconstructed from the Excel reference."""
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from demo.scripts.generate_demo_documents import fonts, label, rule

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "demo/benchmark_phones"
ILLUSTRATIONS = {
    "Q2": {"Аккумулятор": "5500 мАч", "Камера": "50 МП"},
    "Q3": {"Встроенная память": "512 ГБ"},
    "Q4": {"Гарантия": "12 мес"},
    "Q5": {"Экран": "OLED"},
}
# These are demonstration values. The workbook contains no source specifications.
SPECS = {
    "iPhone 15": {"Аккумулятор": "3349 мАч", "Камера": "48 МП", "Встроенная память": "128 ГБ", "Гарантия": "12 мес", "Экран": "OLED"},
    "iPhone 16": {"Аккумулятор": "3561 мАч", "Камера": "48 МП", "Встроенная память": "128 ГБ", "Гарантия": "12 мес", "Экран": "OLED"},
    "iPhone 16 Pro": {"Аккумулятор": "3582 мАч", "Камера": "48 МП", "Встроенная память": "256 ГБ", "Гарантия": "12 мес", "Экран": "OLED"},
    "iPhone 16 Pro Max": {"Аккумулятор": "4685 мАч", "Камера": "48 МП", "Встроенная память": "256 ГБ", "Гарантия": "12 мес", "Экран": "OLED"},
    "Realme GT 6": {"Аккумулятор": "5500 мАч", "Камера": "50 МП", "Встроенная память": "256 ГБ", "Гарантия": "12 мес", "Экран": "AMOLED"},
    "Motorola Edge 60 Pro": {"Аккумулятор": "6000 мАч", "Камера": "50 МП", "Встроенная память": "512 ГБ", "Гарантия": "12 мес", "Экран": "pOLED"},
    "Huawei Pura 80": {"Аккумулятор": "5500 мАч", "Камера": "50 МП", "Встроенная память": "256 ГБ", "Гарантия": "12 мес", "Экран": "OLED"},
    "OnePlus 13": {"Аккумулятор": "6000 мАч", "Камера": "50 МП", "Встроенная память": "512 ГБ", "Гарантия": "12 мес", "Экран": "AMOLED"},
    "Xiaomi Redmi 13C": {"Аккумулятор": "5000 мАч", "Камера": "50 МП", "Встроенная память": "128 ГБ", "Гарантия": "12 мес", "Экран": "IPS LCD"},
    "Tecno Spark 20": {"Аккумулятор": "5000 мАч", "Камера": "50 МП", "Встроенная память": "256 ГБ", "Гарантия": "12 мес", "Экран": "IPS LCD"},
}
USD_PRICES = {
    ("КП_0020", "OnePlus 13", "78200.00"): ("850", "92"),
    ("КП_0020", "iPhone 16 Pro Max", "147108.00"): ("1599", "92"),
}
DATES = {"КП_0004": "2026-11-26", "КП_0012": "2026-11-27"}
SUPPLIERS = [
    "ООО «Учебный поставщик Север»", "ООО «Учебный поставщик Центр»",
    "ИП «Учебная мобильная техника»", "ООО «Учебный импорт»",
]
WIDTH, HEIGHT = A4


def offers():
    groups = defaultdict(dict)
    fixture = json.loads((ROOT / "evaluation/datasets/queries.json").read_text(encoding="utf-8"))
    for query in fixture["queries"]:
        for slot in query["expected"]:
            for row in slot:
                key = row["name"], row["price_rub"]
                fields = groups[row["document"]].setdefault(key, dict(SPECS.get(row["name"], {})))
                fields.update(ILLUSTRATIONS.get(query["id"], {}))
    return groups


def wrapped(c, text, x, y, max_width, *, size=9, leading=13, color="#344054", bold=False):
    font = "DemoBold" if bold else "DemoSans"
    c.setFont(font, size)
    c.setFillColor(HexColor(color))
    words, lines, line = text.split(), [], ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if line and c.stringWidth(candidate, font, size) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    for index, row in enumerate(lines):
        c.drawString(x, y - index * leading, row)
    return y - len(lines) * leading


def supplier_for(ref):
    number = int(ref.rsplit("_", 1)[1])
    return SUPPLIERS[number % len(SUPPLIERS)] + f" № {number:04d}"


def quote_date(ref):
    return DATES.get(ref, "2026-11-27")


def raw_price(ref, name, price):
    foreign = USD_PRICES.get((ref, name, str(price)))
    if foreign:
        amount, rate = foreign
        return f"{amount} USD", rate
    amount = f"{Decimal(price):,.2f}".replace(",", " ").replace(".", ",")
    return f"{amount} руб.", None


def make_pdf(ref, rows, path):
    supplier = supplier_for(ref)
    date = quote_date(ref)
    pdf = Canvas(str(path), pagesize=A4, invariant=1)
    pdf.setTitle(f"Коммерческое предложение {ref} · смартфоны · учебная реконструкция")
    pdf.setAuthor("Синтетический учебный документ; поставщик и реквизиты вымышлены")

    pdf.setFillColor(HexColor("#17324d"))
    pdf.rect(0, HEIGHT - 91, WIDTH, 91, fill=1, stroke=0)
    label(pdf, 805, "ЦЕНТР КОМПЛЕКТАЦИИ · МОБИЛЬНАЯ ТЕХНИКА", 9, "#a9d7d2", bold=True)
    label(pdf, 777, "Коммерческое предложение", 23, "#ffffff", bold=True)
    label(pdf, 751, f"№ {ref}     ·     Дата: {date}", 10, "#e7edf3")
    label(pdf, 730, "Действительно 10 календарных дней", 9, "#c8d7e4")

    label(pdf, 704, "ПОСТАВЩИК", 8, "#60758a", bold=True)
    label(pdf, 687, supplier, 11, "#17324d", bold=True)
    label(pdf, 667, "Покупатель: Учебный отдел снабжения", 9)
    label(pdf, 650, "Категория: Смартфоны", 9)
    label(pdf, 632, "Оплата безналичная · поставка 3–5 рабочих дней", 8, "#60758a")
    usd_rates = {rate for (_, _, _), (_, rate) in USD_PRICES.items() if ref == "КП_0020"}
    if usd_rates:
        label(pdf, 614, f"Курс USD: {next(iter(usd_rates))} руб. за 1 USD", 8, "#60758a")

    y = 586 if usd_rates else 596
    for index, ((name, price), attrs) in enumerate(rows.items(), 1):
        panel_height = 116
        pdf.setFillColor(HexColor("#f2f6f8" if index % 2 else "#f7f9fb"))
        pdf.roundRect(42, y - panel_height + 7, WIDTH - 84, panel_height, 6, fill=1, stroke=0)
        label(pdf, y - 13, f"ПОЗИЦИЯ {index:02d}   ·   1 шт.", 8, "#0b766e", bold=True, x=54)
        brand = "Apple" if name.startswith("iPhone") else name.split()[0]
        label(pdf, y - 31, "Наименование: " + name, 10, "#17324d", bold=True, x=54)
        label(pdf, y - 48, "Бренд: " + brand, 8.5, x=54)
        label(pdf, y - 62, "Модель: " + name, 8.5, x=54)
        details = "Характеристики: " + "; ".join(f"{key}: {value}" for key, value in attrs.items())
        bottom = wrapped(pdf, details, 54, y - 78, WIDTH - 128, size=8, leading=10, color="#344054")
        raw, _ = raw_price(ref, name, price)
        label(pdf, min(bottom - 8, y - 103), "Цена: " + raw, 10, "#17324d", bold=True, x=54)
        y -= panel_height + 9

    footer_y = max(46, y - 2)
    rule(pdf, footer_y + 20)
    label(pdf, footer_y + 4, "Предложение сформировано для тестирования обработки документов.", 7, "#60758a")
    label(pdf, footer_y - 9, "ДЕМО: поставщики, реквизиты и условия вымышлены; не является офертой.", 7, "#60758a")
    pdf.showPage()
    pdf.save()


def generate():
    fonts()
    DEST.mkdir(exist_ok=True, parents=True)
    paths = []
    for ref, rows in sorted(offers().items()):
        path = DEST / f"{ref}_ДЕМО_смартфоны.pdf"
        make_pdf(ref, rows, path)
        paths.append(path)
    archive_path = DEST / "Смартфоны-для-загрузки.zip"
    with ZipFile(archive_path, "w", ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, path.name)
    return archive_path


if __name__ == "__main__":
    print(generate())
