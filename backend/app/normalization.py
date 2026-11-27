import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def norm(value):
    return ' '.join(str(value or '').lower().replace('ё','е').split())


def canonical(name):
    key = norm(name)
    return key if re.fullmatch(r'[a-z][a-z0-9_]*', key) else 'field_' + hashlib.sha256(key.encode()).hexdigest()[:12]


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
         'мес':('time',1), 'месяц':('time',1), 'месяца':('time',1), 'месяцев':('time',1)}


def typed(value, dtype, unit=None):
    if value is None or value == '':
        return None
    if dtype == 'boolean':
        lookup = {'да':True,'нет':False,'true':True,'false':False}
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
    match = re.fullmatch(r'\s*[\d\s.,]+\s*([а-яА-Я]+)?\s*',str(value))
    if isinstance(value,bool):
        return 'boolean', None
    if match:
        return 'number', match[1]
    return 'string', None
