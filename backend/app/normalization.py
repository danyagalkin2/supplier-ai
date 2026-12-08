from difflib import SequenceMatcher
import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

TRANSLIT = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
}
_RU_ENDINGS = (
    'ыми', 'ими', 'ами', 'ями', 'ого', 'его', 'ому', 'ему', 'иях', 'иям',
    'ые', 'ие', 'ое', 'ая', 'яя', 'ый', 'ий', 'ой', 'ем', 'ом', 'ам', 'ям',
    'ах', 'ях', 'ов', 'ев', 'ей', 'ия', 'ии', 'ию', 'ь', 'ы', 'и', 'а', 'у', 'е', 'о', 'ю', 'я',
)


def norm(value):
    return ' '.join(str(value or '').lower().replace('ё', 'е').split())


def stem_word(word):
    w = re.sub(r'[^a-zа-я0-9]', '', norm(word))
    if len(w) <= 4 or not re.search(r'[а-я]', w):
        return w
    for end in _RU_ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 4:
            return w[:-len(end)]
    return w


def stem_tokens(value):
    return [stem_word(w) for w in re.findall(r'[a-zа-я0-9]+', norm(value)) if len(w) >= 2]


def text_similarity(a, b):
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = set(stem_tokens(na)), set(stem_tokens(nb))
    sa, sb = ' '.join(sorted(ta)), ' '.join(sorted(tb))
    seq = max(SequenceMatcher(None, na, nb).ratio(), SequenceMatcher(None, sa, sb).ratio())
    if ta and tb:
        overlap = len(ta & tb) / min(len(ta), len(tb))
        jaccard = len(ta & tb) / len(ta | tb)
        if ta == tb:
            return 1.0
        return max(seq, 0.55 * jaccard + 0.45 * overlap)
    return seq


def canonical(name):
    key = norm(name)
    if re.fullmatch(r'[a-z][a-z0-9_]*', key):
        return key[:64]
    trans = ''.join(TRANSLIT.get(ch, ch) for ch in key)
    slug = re.sub(r'[^a-z0-9]+', '_', trans).strip('_')
    if not slug:
        return 'attr_' + hashlib.sha256(key.encode()).hexdigest()[:10]
    if not slug[0].isalpha():
        slug = 'attr_' + slug
    return slug[:64]


def decimal_number(value):
    if value is None or isinstance(value, bool):
        raise ValueError('Отсутствует число')
    s = re.sub(r'[\s\u202f]', '', str(value)).replace(',', '.')
    s = re.sub(r'(?:руб\.?|₽|USD|EUR|RUB)$', '', s, flags=re.I)
    try:
        result = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError('Некорректное число') from exc
    if not result.is_finite() or abs(result) >= 10**13:
        raise ValueError('Число вне диапазона')
    return result


def rubles(price, currency, rate=None):
    value = decimal_number(price)
    if value <= 0:
        raise ValueError('Цена должна быть положительной')
    if currency == 'RUB':
        exchange = Decimal(1)
    elif currency in ('USD','EUR','CNY'):
        exchange = decimal_number(rate)
        if exchange <= 0:
            raise ValueError('Требуется курс из документа')
    else:
        raise ValueError('Неизвестная валюта')
    return (value * exchange).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


UNITS = {'вт':('power',1), 'квт':('power',1000), 'л':('volume',1), 'мл':('volume',.001),
         'бар':('pressure',1), 'гб':('memory',1), 'gb':('memory',1), 'тб':('memory',1024), 'tb':('memory',1024),
         'мм':('length',1), 'см':('length',10), 'дб':('sound',1), 'в':('voltage',1),
         'мач':('battery',1), 'ма/ч':('battery',1), 'мп':('camera',1),
         'мин':('time_min',1), 'ч':('time_min',60), 'час':('time_min',60),
         'кг':('mass',1000), 'г':('mass',1),
         'мес':('time',1), 'месяц':('time',1), 'месяца':('time',1), 'месяцев':('time',1)}


BASE_UNITS = {'power':'Вт', 'volume':'л', 'pressure':'бар', 'memory':'ГБ',
              'length':'мм', 'sound':'дБ', 'voltage':'В', 'battery':'мАч',
              'camera':'Мп', 'time_min':'мин', 'mass':'г', 'time':'мес'}
MEASUREMENT = re.compile(r'\s*(-?\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d+)?)\s*(.*?)\s*')
BATTERY_UNITS = {'ма/ч', 'ма·ч', 'ма⋅ч', 'мач', 'mah', 'ma·h', 'ma⋅h'}


def unit_key(unit):
    key = norm(unit).rstrip('.')
    if key.replace(' ', '') in BATTERY_UNITS:
        return 'мач'
    return key


def measured_unit(value):
    """Return the dimension's reference unit for a single explicit quantity."""
    if not isinstance(value, str):
        return None
    match = MEASUREMENT.fullmatch(value)
    known = UNITS.get(unit_key(match[2])) if match else None
    if not known:
        return None
    try:
        decimal_number(match[1])
    except ValueError:
        return None
    return BASE_UNITS[known[0]]


def typed(value, dtype, unit=None):
    if value is None or value == '':
        return None
    if dtype == 'boolean':
        lookup = {'да':True,'есть':True,'нет':False,'true':True,'false':False}
        if str(value).lower() not in lookup:
            raise ValueError('Ожидается логическое значение')
        return lookup[str(value).lower()]
    if dtype in ('number','integer'):
        match = MEASUREMENT.fullmatch(str(value))
        if not match:
            raise ValueError('Ожидается число с совместимой единицей')
        number = decimal_number(match[1])
        source = unit_key(match[2])
        target = unit_key(unit)
        if source and source != target:
            u, v = UNITS.get(source), UNITS.get(target)
            if not u or not v or u[0] != v[0]:
                raise ValueError('Несовместимая единица измерения')
            number *= Decimal(str(u[1])) / Decimal(str(v[1]))
        if dtype == 'integer' and number != number.to_integral():
            raise ValueError('Ожидается целое число')
        return int(number) if number == number.to_integral() else float(number)
    return str(value).strip()


def infer(value):
    if isinstance(value, bool):
        return 'boolean', None
    s = str(value).strip()
    if s.lower() in ('да', 'есть', 'нет', 'true', 'false'):
        return 'boolean', None
    match = re.fullmatch(r'\s*-?[\d\s.,]+\s*([а-яА-ЯёЁa-zA-Z/]+)?\s*', s)
    if match:
        return 'number', match[1]
    if unit := measured_unit(s):
        return 'number', unit
    return 'string', None


PIECE_UNITS = {'шт', 'шт.', 'штука', 'штуку', 'штуки', 'штук', 'ед', 'ед.'}
PACK_UNIT = r'(?:упаков(?:ка|ки|ок)|упак\.?|уп\.?)'
PACK_COUNT = re.compile(
    rf'(?<!\w)([1-9]\d{{0,5}})\s*({PACK_UNIT})\s*'
    rf'\(\s*{PACK_UNIT}\s*=\s*([1-9]\d{{0,5}})\s*(?:шт\.?|штук(?:а|и)?)\s*\)', re.I,
)
PER_PIECE = re.compile(r'(?:/\s*(?:ед|шт)\.?|за\s+(?:единицу|штуку))(?!\w)', re.I)


def convert_pack_quantity(evidence, quantity, unit, price, line_total):
    """Convert packages to pieces when the source explicitly states the factor and total confirms it."""
    if not re.fullmatch(PACK_UNIT, norm(unit)) or not evidence:
        return None
    matches = [(m, line) for line in evidence.splitlines() for m in PACK_COUNT.finditer(line)]
    if len(matches) != 1:
        return None
    match, line = matches[0]
    if not PER_PIECE.search(line[:match.start()]):
        return None
    try:
        count = decimal_number(quantity)
        size = Decimal(match[3])
        each, total = decimal_number(price), decimal_number(line_total)
    except ValueError:
        return None
    if count != Decimal(match[1]) or size <= 1 or each <= 0 or total <= 0:
        return None
    pieces = count * size
    if abs(each * pieces - total) > Decimal('0.01') or abs(each * count - total) <= Decimal('0.01'):
        return None
    return {'quantity': str(pieces), 'unit': 'шт', 'package_quantity': match[1],
            'package_unit': match[2], 'units_per_package': match[3]}


def suggested_unit_price(total, quantity, unit):
    if unit and norm(unit) not in PIECE_UNITS:
        return None
    try:
        total, quantity = decimal_number(total), decimal_number(quantity)
        if total <= 0 or quantity <= 0:
            return None
        proposed = (total / quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if proposed > 0 and abs(proposed * quantity - total) <= Decimal('0.01'):
            return proposed
    except (ValueError, ArithmeticError):
        return None
    return None


def normalize_phone_attributes(attributes, diagonal_name, display_name):
    """Separate explicitly named phone measurements from adjacent descriptors."""
    normalized = dict(attributes)
    memory_suffixes = {
        'оперативная память': 'ram', 'озу': 'ram', 'ram': 'ram',
        'встроенная память': 'rom', 'накопитель': 'rom', 'rom': 'rom',
    }
    memory_units = {'гб': 'ГБ', 'gb': 'ГБ', 'тб': 'ТБ', 'tb': 'ТБ'}
    screen_names = {'экран', 'диагональ экрана', 'диагональ дисплея', 'дисплей', norm(diagonal_name)}
    screen_units = {'дюйм', 'дюйма', 'дюймов', 'inch', 'inches', '"', '″'}
    display_types = {'amoled', 'super amoled', 'dynamic amoled', 'dynamic amoled 2x',
                     'oled', 'p-oled', 'ltpo oled', 'ltpo amoled', 'ips', 'ips lcd', 'lcd', 'tft'}

    for name, value in attributes.items():
        if not isinstance(value, str):
            continue
        label = norm(name)
        parts = value.split()
        if (len(parts) == 3 and memory_suffixes.get(label) == norm(parts[-1])
                and norm(parts[1]) in memory_units and parts[0].isdecimal()):
            normalized[name] = f'{parts[0]} {memory_units[norm(parts[1])]}'
            continue
        if label not in screen_names:
            continue
        parts = value.replace('"', ' " ').replace('″', ' ″ ').split(maxsplit=2)
        if len(parts) < 2 or norm(parts[1]) not in screen_units:
            continue
        digits = parts[0].replace(',', '.').split('.')
        if len(digits) > 2 or not all(part.isdecimal() for part in digits):
            continue
        technology = parts[2] if len(parts) == 3 else None
        if technology and norm(technology) not in display_types:
            continue
        diagonal = f'{parts[0]} дюйм'
        if name != diagonal_name and diagonal_name in normalized and norm(normalized[diagonal_name]) != norm(diagonal):
            continue
        explicit_type = next((v for k, v in normalized.items() if norm(k) == norm(display_name)), None)
        if technology and explicit_type and norm(explicit_type) != norm(technology):
            continue
        normalized.pop(name)
        normalized[diagonal_name] = diagonal
        if technology and not explicit_type:
            normalized[display_name] = technology
    return normalized
