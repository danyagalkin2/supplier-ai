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


def typed(value, dtype, unit=None):
    if value is None or value == '':
        return None
    if dtype == 'boolean':
        lookup = {'да':True,'есть':True,'нет':False,'true':True,'false':False}
        if str(value).lower() not in lookup:
            raise ValueError('Ожидается логическое значение')
        return lookup[str(value).lower()]
    if dtype in ('number','integer'):
        match = re.fullmatch(r'\s*(-?[\d\s]+(?:[.,]\d+)?)\s*([А-Яа-яЁёa-zA-Z/]+)?\s*', str(value))
        if not match:
            raise ValueError('Ожидается число с совместимой единицей')
        number = decimal_number(match[1])
        if match[2] and norm(match[2]) != norm(unit):
            u, v = UNITS.get(norm(match[2])), UNITS.get(norm(unit))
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
    return 'string', None
