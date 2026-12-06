"""Preserve PDF text cells in price tables even when printed columns overlap."""
from collections import defaultdict
import re
from typing import NamedTuple

import pymupdf

from .normalization import decimal_number, norm


class PriceRow(NamedTuple):
    evidence: str
    price: str
    model: str | None
    quantity: str | None
    total: str | None


def table_pages(path, pages):
    with pymupdf.open(path) as document:
        for index, page in enumerate(document):
            rows = defaultdict(list)
            for span in page.get_texttrace():
                chars = span['chars']
                value = ''.join((' ' if i and abs(c[2][1]-chars[i-1][2][1]) > 1 else '') + chr(c[0])
                                for i, c in enumerate(chars)).strip()
                if value and span['type'] != 3:
                    x, y = chars[0][2]
                    rows[round(y, 1)].append((x, value))
            ordered = [[v for _, v in sorted(row)] for _, row in sorted(rows.items())]
            if index < len(pages) and any(len(row) >= 3 and price_column(row) is not None for row in ordered):
                pages[index] = '\n'.join(' | '.join(row) for row in ordered)
    return pages


def price_column(row):
    gross = [i for i, cell in enumerate(row) if norm(cell) == 'цена с ндс']
    if len(gross) == 1:
        return gross[0]
    columns = [i for i, cell in enumerate(row) if re.fullmatch(r'цена(?: за (?:единицу|ед\.|шт\.?))?(?:,? (?:руб\.?|₽|rub|usd|eur|cny))?', norm(cell))]
    return columns[0] if len(columns) == 1 else None


def price_row(text, item):
    pages = re.split(r'(?m)^\[Страница \d+\]\n', text)[1:]
    if not item.page or not 1 <= item.page <= len(pages):
        return None
    matches = []
    header = None
    for line in pages[item.page-1].splitlines():
        cells = [c.strip() for c in line.split('|')]
        column = price_column(cells)
        if column is not None:
            header = [norm(c) for c in cells]
            price_index = column
            continue
        if not header or len(cells) != len(header):
            continue
        name_match = any(norm(cell) == norm(item.name) or norm(cell).startswith(norm(item.name)+' ') for cell in cells)
        if not name_match and not (item.model in cells and item.brand in cells):
            continue
        if 'модель' in header and item.model and item.model not in cells and item.brand not in cells:
            continue
        try:
            price = decimal_number(cells[price_index])
        except ValueError:
            continue
        if price > 0:
            values = dict(zip(header, cells))
            matches.append(PriceRow(line, str(price), values.get('модель', item.model),
                                    values.get('кол-во'), values.get('сумма с ндс')))
    return matches[0] if len(matches) == 1 else None
