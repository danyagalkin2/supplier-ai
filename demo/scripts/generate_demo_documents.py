"""Create seven explicitly synthetic, reproducible Russian PDF examples."""
from pathlib import Path
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

OUTPUT = Path(__file__).resolve().parents[1] / "synthetic_documents"
TEAL, INK, MUTED = "#00685e", "#153c3c", "#536765"
WIDTH, HEIGHT = A4


def fonts():
    font_dirs = [
        (Path("/System/Library/Fonts/Supplemental"), "Arial.ttf", "Arial Bold.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu"), "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
    ]
    for directory, regular, bold in font_dirs:
        if (directory / regular).exists() and (directory / bold).exists():
            pdfmetrics.registerFont(TTFont("DemoSans", str(directory / regular)))
            pdfmetrics.registerFont(TTFont("DemoBold", str(directory / bold)))
            return
    raise RuntimeError("Для генерации PDF установите DejaVu Sans или Arial.")


def label(c, y, text, size=11, color=INK, *, x=44, bold=False):
    c.setFont("DemoBold" if bold else "DemoSans", size)
    c.setFillColor(HexColor(color))
    c.drawString(x, y, text)


def rule(c, y):
    c.setStrokeColor(HexColor("#c3d5d2"))
    c.line(44, y, WIDTH - 44, y)


def page(doc_id, filename, title):
    c = Canvas(str(OUTPUT / filename), pagesize=A4, invariant=1)
    c.setTitle(title + " · " + doc_id)
    c.setAuthor("Supplier AI · синтетический демонстрационный материал")
    c.setFillColor(HexColor(TEAL))
    c.rect(0, HEIGHT - 9, WIDTH, 9, fill=1, stroke=0)
    label(c, 786, "СИНТЕТИЧЕСКИЙ ДЕМОНСТРАЦИОННЫЙ МАТЕРИАЛ", 9, TEAL, bold=True)
    label(c, 747, title, 25, bold=True)
    label(c, 723, doc_id + "   /   24 ноября 2026", 11, MUTED)
    rule(c, 705)
    rule(c, 47)
    label(c, 31, "Учебный документ. Все реквизиты и товарные модели вымышлены.", 8, MUTED)
    label(c, 31, "1 / 1", 8, MUTED, x=527)
    return c


def quotation(code, filename, supplier, category, items, terms, rate=None):
    c = page("ДМ-" + code, filename, "Коммерческое предложение")
    label(c, 677, "Поставщик: " + supplier, 12, bold=True)
    label(c, 656, "Дата: 2026-11-24")
    label(c, 635, "Действительно до: 2026-12-24")
    label(c, 614, "Категория: " + category)
    y = 579
    for idx, (name, brand, model, specs, price) in enumerate(items, 1):
        c.setFillColor(HexColor("#e9f3f0"))
        c.rect(44, y-5, WIDTH-88, 22, fill=1, stroke=0)
        label(c, y+2, f"ПОЗИЦИЯ {idx:02d}    /    Цена за одну штуку", 9, TEAL, x=53, bold=True)
        for key, value in [("Наименование", name), ("Бренд", brand), ("Модель", model),
                            ("Характеристики", specs), ("Цена", price)]:
            y -= 20
            label(c, y, f"{key}: {value}", 10.5, x=53, bold=key in {"Наименование", "Цена"})
        y -= 32
    if rate:
        label(c, y, rate)
        y -= 23
    rule(c, y+7)
    label(c, y-13, "Условия поставки: в течение 5 рабочих дней после оплаты.", 10)
    label(c, y-33, terms, 10, MUTED)
    c.showPage()
    c.save()


def generate():
    fonts()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    kettle, cooker = "Чайники электрические", "Мультиварки"
    quote = "ООО «Учебная мануфактура Вея»"
    kettle201 = ("Чайник Veya K-201", "Veya", "K-201", "Объём: 1,2 л; Мощность: 1,8 кВт", "2 480,50 руб.")
    kettle202 = ("Чайник Veya K-202", "Veya", "K-202", "Мощность: 2 кВт; Объём: 1,7 л", "2 910,00 руб.")
    quotation("А-101", "A-multiple.pdf", quote, kettle, [kettle201, kettle202],
              "Оплата по счёту. Цены включают доставку одной партии.")
    quotation("Б-102", "B-attribute.pdf", quote, kettle, [
        ("Чайник Veya Quiet-45", "Veya", "Quiet-45", "Мощность: 1,6 кВт; Уровень шума: 45 дБ", "3 760 руб.")
    ], "Показатель шума указан производителем при работе прибора.")
    quotation("В-103", "C-alias.pdf", quote, cooker, [
        ("Мультиварка Veya Cup-6", "Veya", "Cup-6", "Вместимость чаши: 6 л; Мощность: 0,8 кВт", "4 850 руб.")
    ], "В комплект поставки входит съёмная чаша.")
    quotation("Г-104", "D-category.pdf", "ООО «Учебные садовые машины»", "Роботизированные газонокосилки", [
        ("Роботизированная газонокосилка Luga R-40", "Luga", "R-40", "Ширина скашивания: 40 см", "58 200 руб.")
    ], "В комплект входит зарядная станция.")
    quotation("Д-105", "E-currency.pdf", "ООО «Учебный импорт Вея»", kettle, [
        ("Чайник Veya Import-150", "Veya", "Import-150", "Мощность: 2,2 кВт; Объём: 2 л", "150 USD")
    ], "Оплата в рублях по курсу из настоящего документа.", rate="Курс USD: 95 руб. за доллар США.")
    quotation("Е-106", "F-missing-price.pdf", quote, kettle, [
        ("Чайник Veya K-Plus", "Veya", "K-Plus", "Мощность: 2 кВт; Объём: 1,8 л", "по отдельному запросу")
    ], "Цена уточняется при подтверждении партии.")
    c = page("РЭ-107", "G-manual.pdf", "Руководство по эксплуатации")
    label(c, 673, "Электрический чайник Veya K-201", 15, bold=True)
    sections = [
        ("Перед первым включением", "Промойте колбу чистой водой, затем установите её на основание."),
        ("Наполнение", "Наливайте воду между отметками минимального и максимального уровня."),
        ("Уход", "После отключения прибора протрите корпус мягкой влажной тканью."),
    ]
    y = 620
    for heading, instruction in sections:
        label(c, y, heading, 12, TEAL, bold=True)
        label(c, y-22, instruction, 10.5)
        y -= 84
    c.showPage()
    c.save()


if __name__ == "__main__":
    generate()
