"""Read a suspect unit from the original scan, keeping the model response intact."""
import base64
import csv
import io
from hashlib import sha256
import re
import subprocess
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

import numpy as np
from PIL import Image, ImageOps

from .deskew import deskew_image, png_bytes as png, render_pdf_page, tesseract_bin
from .normalization import UNITS, norm

_MONEY_START_RE = re.compile(r'(?<!\d)\d[\d ]*[.,]\d{2}(?!\d|\s*(?:л|n|мм|см|м|кг|г)\b)', re.I)


def tesseract(data, languages, mode):
    args = [tesseract_bin(), 'stdin', 'stdout', '-l', languages, *mode]
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=60).stdout.decode()


@lru_cache(maxsize=1)
def _rapid_eslav_engine():
    try:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        return RapidOCR(params={
            'Rec.ocr_version': OCRVersion.PPOCRV5,
            'Rec.lang_type': LangRec.ESLAV,
            'Rec.model_type': ModelType.MOBILE,
        })
    except Exception:
        return None


def _rapid_eslav_lines(image: Image.Image) -> list[str]:
    engine = _rapid_eslav_engine()
    if engine is None:
        return []
    try:
        res = engine(np.asarray(image.convert('RGB')))
        return [txt.strip() for txt in (getattr(res, 'txts', None) or ()) if txt and txt.strip()]
    except Exception:
        return []


def measure_pattern(name):
    return re.compile(r'(?<!\w)' + re.escape(norm(name)) +
                      r'\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*([^\W\d_]+[³²3]?)', re.I)


def choose_unit(readings, name, value, expected):
    pattern = measure_pattern(name)
    units = set()
    unknown = []
    for reading in readings:
        matches = pattern.findall(norm(reading))
        if not matches:
            continue
        if len(matches) != 1 or matches[0][0].replace(',', '.') != value.replace(',', '.'):
            return None
        unit = matches[0][1]
        if (not expected and unit in UNITS) or expected and (unit == norm(expected) or
                         unit in UNITS and expected in UNITS and UNITS[unit][0] == UNITS[expected][0]):
            units.add(unit)
        elif not expected:
            unknown.append(unit)
    if not units and len(unknown) >= 2 and len(set(unknown)) == 1:
        symbol = unknown[0]
        # An independently repeated unfamiliar unit may be real. Short OCR lookalikes
        # (BT, n) need a reference or a human decision.
        if len(symbol) >= 3 and symbol.isalpha():
            return symbol
    return units.pop() if len(units) == 1 else None


def _box_for_words(image, words, pad_x=4, pad_y=4):
    return (
        max(0, min(int(w['left']) for w in words) - pad_x),
        max(0, min(int(w['top']) for w in words) - pad_y),
        min(image.width, max(int(w['left']) + int(w['width']) for w in words) + pad_x),
        min(image.height, max(int(w['top']) + int(w['height']) for w in words) + pad_y),
    )


def _locate_name_y(lines, product_name):
    """Find the vertical top coordinate of the product heading line on the page."""
    target = norm(product_name)
    if not target or len(target) < 4:
        return None
    tokens = [t for t in re.findall(r'\w+', target) if len(t) >= 2]
    distinctive = [t for t in tokens if len(t) >= 4 or any(c.isdigit() for c in t)]
    best = []
    for row in lines:
        line = norm(' '.join(w['text'] for w in row))
        if target in line:
            best.append((1.0, int(row[0]['top'])))
            continue
        ratio = SequenceMatcher(None, line, target).ratio()
        overlap = sum(t in line for t in tokens) / max(1, len(tokens)) if tokens else 0.0
        # Handle table rows where price columns appear on the same Y line as the product name.
        dist_overlap = sum(t in line for t in distinctive) / max(1, len(distinctive)) if distinctive else 0.0
        score = max(ratio, overlap if len(tokens) >= 2 else 0.0, 0.90 * dist_overlap if len(distinctive) >= 2 else 0.0)
        if score >= 0.72:
            best.append((score, int(row[0]['top'])))
    best.sort(key=lambda pair: pair[0], reverse=True)
    if not best:
        return None
    if len(best) > 1 and best[0][0] - best[1][0] < 0.05:
        return None
    return best[0][1]


def _row_context(image, lines, target_words, *, include_above=True, include_below=False, min_y=None):
    """Expand a matched line inside the current item bounds without spilling into neighbors."""
    if not target_words:
        return target_words
    top = min(int(w['top']) for w in target_words)
    collected = list(target_words)
    if include_above:
        floor_y = min_y if min_y is not None else top - int(0.045 * image.height)
        above = [row for row in lines if floor_y <= int(row[0]['top']) < top and top - int(row[0]['top']) <= 0.09 * image.height]
        for row in above[-4:]:
            collected.extend(row)
    if include_below:
        below = [row for row in lines if 0 < int(row[0]['top']) - top <= 0.065 * image.height]
        for row in below[:4]:
            collected.extend(row)
    return collected


class UnitReader:
    def __init__(self, path):
        self.path = path
        self.pages = {}
        self.readings = {}

    def read_crop(self, image, data, raw_line=False):
        key = sha256(data).digest()
        if key not in self.readings:
            standard = tuple(tesseract(data, lang, ['--psm', '7']).strip() for lang in ('rus+eng', 'rus'))
            self.readings[key] = (standard, tuple(_rapid_eslav_lines(image)))
        standard, rapid = self.readings[key]
        extra = (self.read_tight(data),) if raw_line else ()
        return [*standard, *extra, *rapid]

    def read_tight(self, data):
        key = sha256(data).digest(), 13
        if key not in self.readings:
            self.readings[key] = tesseract(data, 'rus', ['--psm', '13']).strip()
        return self.readings[key]

    def page(self, number):
        if number not in self.pages:
            raw = render_pdf_page(self.path, number, dpi=300)
            image, _, _, _ = deskew_image(raw)
            groups = defaultdict(list)
            tsv = tesseract(png(image), 'rus+eng', ['tsv'])
            for word in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
                if word['level'] == '5' and word['text'].strip():
                    groups[word['block_num'], word['par_num'], word['line_num']].append(word)
            self.pages[number] = image, list(groups.values())
        return self.pages[number]

    def item_crop(self, number, product_name, *, price=None):
        """Return PNG bytes for the visual block of a single product item (name through specs/price)."""
        if not number or not product_name:
            return None
        try:
            image, lines = self.page(number)
            name_y = _locate_name_y(lines, product_name)
            if name_y is None:
                return None
            block = [row for row in lines if name_y - 6 <= int(row[0]['top']) <= name_y + 0.14 * image.height]
            if not block:
                return None
            words = []
            price_digits = re.sub(r'\D', '', str(price or '').split('.')[0])
            for row in block[:5]:
                words.extend(row)
                row_digits = re.sub(r'\D', '', ''.join(w['text'] for w in row))
                if price_digits and len(price_digits) >= 2 and price_digits in row_digits:
                    break
            cropped = ImageOps.expand(image.crop(_box_for_words(image, words, pad_x=24, pad_y=12)), border=12, fill='white')
            return png(cropped)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def fragment(self, number, anchors, raw_line=False, *, product_name=None, price=None, attr_name=None):
        """Locate a unique printed line inside the item's own block."""
        anchors = [norm(a) for a in anchors if a and len(a.strip()) >= 3]
        if not anchors or not number:
            return [], None
        try:
            image, lines = self.page(number)
            name_y = _locate_name_y(lines, product_name)
            search_lines = lines
            if name_y is not None:
                scoped = [row for row in lines if name_y - 6 <= int(row[0]['top']) <= name_y + 0.18 * image.height]
                if scoped:
                    search_lines = scoped
            price_digits = re.sub(r'\D', '', str(price or '').split('.')[0])
            tail_anchors = []
            for a in anchors:
                if price_digits and len(price_digits) >= 2:
                    p_pat = r'\s*'.join(map(re.escape, price_digits))
                    pm = re.search(p_pat, a)
                    if pm:
                        tail_anchors.append(a[pm.start():])
                        continue
                m = _MONEY_START_RE.search(a)
                if m:
                    tail_anchors.append(a[m.start():])
            all_anchors = anchors + tail_anchors
            attr_tokens = [t for t in re.findall(r'\w+', norm(attr_name)) if len(t) >= 3] if attr_name else []
            ranked = []
            for words in search_lines:
                line = norm(' '.join(w['text'] for w in words))
                score = max(SequenceMatcher(None, line, a).ratio() for a in all_anchors)
                if price_digits and len(price_digits) >= 2 and price_digits in re.sub(r'\D', '', line):
                    score += 0.5
                if attr_tokens and all(t in line for t in attr_tokens):
                    score += 0.55
                ranked.append((score, words))
            ranked.sort(key=lambda pair: pair[0], reverse=True)
            if not ranked or ranked[0][0] < .60 or len(ranked) > 1 and ranked[0][0] - ranked[1][0] < .07:
                return [], None
            matched = ranked[0][1]
            matched_text = ' '.join(w['text'] for w in matched)
            matched_digits = re.sub(r'\D', '', matched_text)
            is_price_line = bool(
                (price_digits and len(price_digits) >= 2 and price_digits in matched_digits)
                or (not price_digits and _MONEY_START_RE.search(matched_text))
            )
            context = _row_context(
                image,
                lines,
                matched,
                include_above=not raw_line,
                include_below=not raw_line and not is_price_line,
                min_y=(name_y - 6 if name_y is not None else None),
            )
            return self.reread(image, matched, raw_line=raw_line, context_words=context)
        except (OSError, ValueError, subprocess.SubprocessError):
            return [], None

    def reread(self, image, words, raw_line=False, context_words=None):
        line = ImageOps.expand(image.crop(_box_for_words(image, words)), border=12, fill='white')
        zoom = line.resize((line.width * 2, line.height * 2), Image.Resampling.LANCZOS)
        ocr_crop = png(zoom)
        readings = self.read_crop(zoom, ocr_crop, raw_line)
        if context_words and context_words is not words:
            wide = ImageOps.expand(image.crop(_box_for_words(image, context_words, pad_x=24, pad_y=12)), border=12, fill='white')
            display_crop = png(wide)
        else:
            display_crop = ocr_crop
        return readings, base64.b64encode(display_crop).decode()

    def read(self, page, evidence, attr, expected, product_name=None):
        if not page or not evidence:
            return None, None
        try:
            image, lines = self.page(page)
            name_y = _locate_name_y(lines, product_name)
            search_lines = lines
            if name_y is not None:
                scoped = [row for row in lines if name_y - 6 <= int(row[0]['top']) <= name_y + 0.16 * image.height]
                if scoped:
                    search_lines = scoped
            candidates = []
            evidence_text = norm(evidence)
            label = norm(attr.name)
            number = re.compile(r'(?<![\d.,])' + re.escape(attr.value.strip().replace(',', '.')) + r'(?!\d|[.]\d)')
            quote_words = set(re.findall(r'\w+', evidence_text))
            for words in search_lines:
                line = norm(' '.join(w['text'] for w in words))
                if label not in line or not number.search(line.replace(',', '.').rstrip('.')):
                    continue
                tokens = re.findall(r'\w+', line)
                overlap = sum(token in quote_words for token in tokens) / max(1, len(tokens))
                # Nearby text distinguishes identical measurements in different products.
                y = int(words[0]['top'])
                previous = [norm(' '.join(w['text'] for w in row)) for row in lines
                            if 0 < y - int(row[0]['top']) < 0.06 * image.height]
                context = max((SequenceMatcher(None, row, norm(part)).ratio()
                               for row in previous for part in evidence.splitlines()
                               if len(part.strip()) >= 12), default=0)
                score = .75 * overlap + .25 * context
                if product_name and any(norm(product_name) in row for row in previous):
                    score += .3
                if overlap >= .55 or name_y is not None:
                    candidates.append((score, words))
            candidates.sort(key=lambda c: c[0], reverse=True)
            if not candidates or len(candidates) > 1 and candidates[0][0] - candidates[1][0] < .045:
                return None, None
            full_line = candidates[0][1]
            context_words = _row_context(
                image, lines, full_line, include_above=True, include_below=True,
                min_y=(name_y - 6 if name_y is not None else None),
            )
            # Keep the label, number and following unit for OCR, excluding adjacent attributes.
            words = full_line
            label_tokens = norm(attr.name).split()
            for start in range(len(full_line)):
                names = [norm(w['text']).strip(',:;') for w in full_line[start:start + len(label_tokens)]]
                if names == label_tokens:
                    end = start + len(label_tokens)
                    words = full_line[start:min(len(full_line), end + 3)]
                    break
            readings, crop = self.reread(image, words, context_words=context_words)
            readings.append(' '.join(w['text'] for w in words))
            unit = choose_unit(readings, attr.name, attr.value.strip(), norm(expected))
            if not unit:
                tight = ImageOps.expand(image.crop(_box_for_words(image, words)), border=12, fill='white')
                tight_png = png(tight.resize((tight.width * 2, tight.height * 2), Image.Resampling.LANCZOS))
                extra = self.read_tight(tight_png)
                unit = choose_unit([*readings, extra], attr.name, attr.value.strip(), norm(expected))
            return unit, crop
        except (OSError, subprocess.SubprocessError, ValueError):
            return None, None
