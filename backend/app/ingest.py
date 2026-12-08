import asyncio
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import re
import base64
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select

from .db import (Activity, Attribute, Binding, Candidate, Category, Document, Job,
                 Notification, Offer, Product, Review, Supplier, DATA, ROOT)
from .normalization import (PIECE_UNITS, canonical, convert_pack_quantity, decimal_number, infer, norm,
                            normalize_phone_attributes, rubles, stem_tokens, suggested_unit_price,
                            text_similarity, typed, unit_key)

VOCAB = json.loads((ROOT / 'backend/config/vocabulary.json').read_text(encoding='utf-8'))
CATEGORY_STEMS = {
    'чайник': 'Чайники электрические',
    'мультиварк': 'Мультиварки',
    'кофемашин': 'Кофемашины и кофеварки',
    'кофеварк': 'Кофемашины и кофеварки',
    'микроволнов': 'Микроволновые печи',
    'свч': 'Микроволновые печи',
    'телефон': 'Смартфоны',
    'смартфон': 'Смартфоны',
}
TYPE_LABELS = {'number': 'Число', 'integer': 'Целое', 'string': 'Текст', 'boolean': 'Да / нет', 'enum': 'Выбор'}
_NOISE_ATTR_RE = re.compile(r'@|\+7\s*\(|\b(?:инн|руб|₽|usd|eur|cny|цена|итого|сумма)\b', re.I)

_SUPPLIER_FORM = re.compile(
    r'^(?:ООО|ИП|АО|ПАО|НАО|ЗАО|ОАО|ГУП|МУП|ФГУП|АНО|НКО|СПК|ТСЖ|СНТ)\b', re.I
)


def supplier_problem(name):
    value = ' '.join((name or '').split()).strip()
    if not value:
        return 'Поставщик не распознан'
    match = _SUPPLIER_FORM.match(value)
    if not match:
        return 'Проверьте поставщика: нет корректной организационной формы (например, ООО, ИП или АО)'
    if not re.search(r'[a-zа-яё]', value[match.end():], re.I):
        return 'Проверьте поставщика: после организационной формы нет названия'
    return None


def suspicious_name(name):
    value = (name or '').strip()
    if not any(c.isalpha() for c in value) or len(value) > 100 or re.search(r'[@|<>]|[!?]{2,}', value):
        return True
    if re.search(r'[a-zа-яё]', value, re.I) and re.search(r'\d', value):
        return True
    return any(re.search(r'[a-z]', part, re.I) and re.search(r'[а-яё]', part, re.I)
               for part in re.findall(r'[a-zа-яё]+', value, re.I))


def notification_visible(s, notification):
    if notification.kind not in ('category_added', 'attribute_added'):
        return True
    is_category = notification.kind == 'category_added'
    obj = s.get(Category, notification.category_id) if is_category else s.get(Attribute, notification.attribute_id)
    label = (notification.details or {}).get('category_name' if is_category else 'attribute_name') or (obj.name if obj else '')
    return suspicious_name(label)


def one(session, cls, **fields):
    return session.scalar(select(cls).filter_by(**fields))


def find_supplier(session, name, inn=None):
    """Reuse a supplier by INN or exact normalized name; never merge conflicting INNs."""
    if inn:
        found = one(session, Supplier, identity=inn)
        if found:
            return found
    matches = [supplier for supplier in session.scalars(select(Supplier))
               if norm(supplier.name) == norm(name) and (not inn or not supplier.inn or supplier.inn == inn)]
    return matches[0] if len(matches) == 1 else None


def add(session, cls, **fields):
    obj = cls(**fields)
    session.add(obj)
    session.flush()
    return obj


def notify(s, kind, message, *, category_id=None, attribute_id=None, document_id=None, details=None):
    if kind in ('category_added', 'attribute_added'):
        obj = s.get(Category, category_id) if kind == 'category_added' else s.get(Attribute, attribute_id)
        label = (details or {}).get('attribute_name' if kind == 'attribute_added' else 'category_name') or (obj.name if obj else '')
        if not suspicious_name(label):
            return None
    existing = s.scalar(
        select(Notification).where(
            Notification.kind == kind,
            Notification.category_id == category_id,
            Notification.attribute_id == attribute_id,
            Notification.status == 'unread',
        )
    )
    if existing:
        return existing
    return add(
        s,
        Notification,
        kind=kind,
        message=message,
        category_id=category_id,
        attribute_id=attribute_id,
        document_id=document_id,
        status='unread',
        details=details or {},
    )


def definitions(s, cat):
    return list(s.scalars(select(Attribute).join(Binding).where(Binding.category_id == cat.id)))


def define(s, cat, key, name, dtype, unit=None, aliases=()):
    attr = one(s, Attribute, key=key)
    if attr is None:
        attr = add(s, Attribute, key=key, name=name, dtype=dtype, unit=unit, aliases=list(dict.fromkeys(aliases)))
    if not s.get(Binding, (cat.id, attr.id)):
        add(s, Binding, category_id=cat.id, attribute_id=attr.id, schema_version=cat.schema_version)
    return attr


def resolve(s, cat, name):
    target = norm(name)
    return next((a for a in definitions(s, cat) if target in {
        norm(label) for label in [a.name, a.key, *(a.aliases or [])]}), None)


def _unique_key(s, cls, base_name):
    base = canonical(base_name)
    candidate = base
    idx = 2
    while one(s, cls, key=candidate) is not None:
        suffix = f'_{idx}'
        candidate = base[:64 - len(suffix)] + suffix
        idx += 1
    return candidate


def _vocab_match(raw_name, value=None):
    target = norm(raw_name)
    matches = [
        (key, label, dtype, unit, aliases)
        for key, (label, dtype, unit, aliases) in VOCAB.items()
        if target in {norm(key), norm(label), *(norm(a) for a in aliases)}
    ]
    if not matches:
        return None
    if value is not None:
        for item in matches:
            try:
                typed(value, item[2], item[3])
                return item
            except ValueError:
                pass
    return matches[0]


def _similar_attribute(cat_attrs, raw_name):
    best_attr, best_score = None, 0.0
    for a in cat_attrs:
        for label in [a.name, *(a.aliases or [])]:
            score = text_similarity(raw_name, label)
            if score > best_score:
                best_attr, best_score = a, score
    return best_attr, best_score


def category(s, name, status=None, doc_id=None):
    raw = (name or 'Категория не определена').strip()
    is_undefined = not name or norm(raw) == 'категория не определена'
    all_cats = [c for c in s.scalars(select(Category)) if c.status != 'rejected']

    # 1. Exact match by name or aliases.
    for c in all_cats:
        if norm(raw) in {norm(c.name), *(norm(a) for a in (c.aliases or []))}:
            return c

    if is_undefined:
        cat_status = status or 'pending'
        cat = add(s, Category, key=_unique_key(s, Category, raw), name=raw, status=cat_status)
        if cat_status == 'pending':
            notify(s, 'critical', 'Не удалось определить категорию в документе — проверьте вручную',
                   category_id=cat.id, document_id=doc_id)
        return cat

    # 2. Similarity matching across existing categories + known category stems.
    raw_stems = stem_tokens(raw)
    raw_low = norm(raw)
    stem_matched = None
    for stem, canonical_name in (CATEGORY_STEMS.items() if status != 'pending' else ()):
        if stem in raw_low:
            stem_matched = next((c for c in all_cats if norm(c.name) == norm(canonical_name)), None)
            if stem_matched:
                break

    best_cat, best_score = None, 0.0
    for c in all_cats:
        for label in [c.name, *(c.aliases or [])]:
            score = text_similarity(raw, label)
            c_stems = stem_tokens(label)
            if len(raw_stems) == 1 and len(raw_stems[0]) >= 5 and raw_stems[0] in c_stems:
                score = max(score, 0.9)
            if score > best_score:
                best_cat, best_score = c, score

    if stem_matched and len(raw_stems) <= 1:
        best_cat, best_score = stem_matched, max(best_score, 0.9)
    elif stem_matched and best_score < 0.80:
        best_cat, best_score = stem_matched, 0.72

    if best_cat and best_score >= 0.80:
        best_cat.aliases = list(dict.fromkeys([*(best_cat.aliases or []), raw]))
        return best_cat

    if status is not None:
        return add(s, Category, key=_unique_key(s, Category, raw), name=raw, status=status)

    # New categories are available immediately and reported in notifications.
    cat = add(s, Category, key=_unique_key(s, Category, raw), name=raw, status='active')
    notify(
        s,
        'category_added',
        f'Автоматически добавлена новая категория «{raw}»',
        category_id=cat.id,
        document_id=doc_id,
        details={'category_name': raw},
    )
    return cat


def recover_declared_category(s, text, items):
    """Use a unique declared heading to fill missing categories from the active registry."""
    missing = [item for item in items if not norm(item.get('category')) or
               norm(item['category']) == 'категория не определена']
    if not missing:
        return None

    prefixes = ('коммерческое предложение на поставку ', 'категория:', 'предмет поставки:')
    declarations = set()
    for line in (text or '').splitlines():
        heading = norm(line.strip(' #|'))
        for prefix in prefixes:
            if heading.startswith(prefix):
                label = heading[len(prefix):].strip(' .:«»"')
                if label:
                    declarations.add(tuple(stem_tokens(label)))
                break
    if len(declarations) != 1:
        return None
    declared = declarations.pop()
    if not declared:
        return None

    matches = [
        cat for cat in s.scalars(select(Category).where(Category.status == 'active'))
        if declared in {tuple(stem_tokens(label)) for label in (cat.name, *(cat.aliases or []))}
    ]
    if len(matches) != 1:
        return None
    target = matches[0]
    accepted = {tuple(stem_tokens(label)) for label in (target.name, *(target.aliases or []))}
    if any(tuple(stem_tokens(item['category'])) not in accepted for item in items if item not in missing):
        return None
    for item in missing:
        item['category'] = target.name
    return target


def register(s, path, filename):
    path = Path(path)
    original = path.with_suffix(Path(filename).suffix.lower())
    with (original if original.is_file() else path).open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    doc = one(s, Document, file_hash=digest)
    if doc:
        return doc, False
    doc = add(s, Document, filename=filename, file_hash=digest, path=str(path.resolve()))
    add(s, Job, document_id=doc.id)
    return doc, True


def _display_attr_name(raw_key):
    cleaned = ' '.join(str(raw_key or '').strip().split())
    if not cleaned:
        return cleaned
    return cleaned[0].upper() + cleaned[1:]


def _attribute_critical_reason(raw_key, value, dtype, unit, cat_attrs):
    n = norm(raw_key)
    if len(n) < 2 or len(raw_key.strip()) > 60 or n.isdigit() or _NOISE_ATTR_RE.search(raw_key):
        return 'Некорректное или шумное название характеристики'
    best_attr, best_score = _similar_attribute(cat_attrs, raw_key)
    if best_attr and 0.68 <= best_score < 0.85:
        return f'Похоже на характеристику «{best_attr.name}»'
    try:
        typed(value, dtype, unit)
    except ValueError:
        return 'Не удалось привести значение к типу'
    return None


def _confirm_repeated_attribute(s, cat, attr):
    """Auto-clear pending attribute notifications once an attribute appears consistently 3+ times."""
    existing = sum(
        1 for p_attrs in s.scalars(select(Product.attrs).where(Product.category_id == cat.id))
        if attr.key in (p_attrs or {})
    )
    if existing >= 2:
        for n in s.scalars(
            select(Notification).where(
                Notification.kind == 'attribute_added',
                Notification.category_id == cat.id,
                Notification.attribute_id == attr.id,
                Notification.status == 'unread',
            )
        ):
            n.status = 'read'


def _promote_repeated_candidate(s, cat, raw_key, value, attrs):
    """Promote an attribute that occurred 3+ times in the category with a consistent type."""
    n = norm(raw_key)
    if len(n) < 2 or len(raw_key.strip()) > 60 or n.isdigit() or _NOISE_ATTR_RE.search(raw_key):
        return False
    dtype, unit = infer(value)
    try:
        current_typed = typed(value, dtype, unit)
    except ValueError:
        return False
    if current_typed is None:
        return False
    target_stems = tuple(stem_tokens(raw_key))
    pending = list(
        s.scalars(
            select(Candidate)
            .join(Product)
            .where(Product.category_id == cat.id, Candidate.status == 'pending')
        )
    )
    matches = []
    for cand in pending:
        if norm(cand.name) != n and (not target_stems or tuple(stem_tokens(cand.name)) != target_stems):
            continue
        c_dtype, c_unit = infer(cand.value)
        if c_dtype != dtype or norm(c_unit) != norm(unit):
            continue
        try:
            typed_val = typed(cand.value, dtype, unit)
        except ValueError:
            continue
        if typed_val is not None:
            matches.append((cand, typed_val))
    if len(matches) < 2:
        return False
    display_name = _display_attr_name(raw_key)
    attr_key = canonical(display_name)
    existing_key = one(s, Attribute, key=attr_key)
    if existing_key and (existing_key.dtype != dtype or norm(existing_key.unit) != norm(unit)):
        attr_key = _unique_key(s, Attribute, f'{cat.key}_{display_name}')
    attr = define(s, cat, attr_key, display_name, dtype, unit, [raw_key])
    cat.schema_version += 1
    attrs[attr.key] = current_typed
    for cand, typed_val in matches:
        prod = s.get(Product, cand.product_id)
        if prod:
            prod.attrs = {**(prod.attrs or {}), attr.key: typed_val}
            prod.schema_version = cat.schema_version
        cand.status = 'approved'
        cand.resolution = attr.key
    for n_row in s.scalars(
        select(Notification).where(
            Notification.category_id == cat.id,
            Notification.status == 'unread',
            Notification.kind.in_(['attribute_added', 'critical']),
        )
    ):
        if n_row.attribute_id == attr.id or norm((n_row.details or {}).get('attribute_name')) == n:
            n_row.status = 'read'
    return True


_MONEY_LINE_RE = re.compile(r'(?<!\d)\d+[.,]\d{2}(?!\d)')


def _price_lines(text):
    return [line.strip(' |#') for line in (text or '').splitlines() if _MONEY_LINE_RE.search(line)]


def _vision_client():
    from .llm import LLMClient
    client = LLMClient()
    return client if client.config.get('POLZA_API_KEY') else None


def _try_vision_repair(client, image_png, hint):
    from .llm import LLMError
    from .structured_extraction import repair_with_vision
    try:
        return repair_with_vision(client, image_png, hint=hint)
    except (LLMError, ValueError, RuntimeError):
        return None


def verify_scan_identity(item, unit_reader, scan):
    if unit_reader and scan:
        from .structured_extraction import has_alnum_model, has_ocr_artifact
        bad_name = has_ocr_artifact(item.get('name'))
        model_check = has_alnum_model(item.get('name'), item.get('model'))
        bad_attrs = [k for k in (item.get('attributes') or {}) if has_ocr_artifact(k, attribute=True)]
        if (bad_name or bad_attrs or model_check) and (client := _vision_client()):
            crop_png = unit_reader.item_crop(item.get('page'), item.get('name'), price=item.get('price'))
            if crop_png:
                repaired = _try_vision_repair(
                    client, crop_png,
                    f"Сверь название товара и код модели «{item.get('name')}» (модель: {item.get('model') or '—'}) и характеристики {bad_attrs or []}",
                )
                if repaired:
                    if (bad_name or model_check) and repaired.corrected_name and not has_ocr_artifact(repaired.corrected_name):
                        item['name'] = repaired.corrected_name.strip()
                    if repaired.corrected_model and not has_ocr_artifact(repaired.corrected_model):
                        item['model'] = repaired.corrected_model.strip()
                    if not item.get('currency') and repaired.currency:
                        item['currency'] = repaired.currency
                    if bad_attrs and repaired.attributes:
                        updated = dict(item.get('attributes') or {})
                        for bad_k in bad_attrs:
                            updated.pop(bad_k, None)
                        for ra in repaired.attributes:
                            if ra.name.strip():
                                val = ra.value.strip()
                                if ra.unit and not val.casefold().endswith(ra.unit.strip().casefold()):
                                    val += ' ' + ra.unit.strip()
                                updated[ra.name.strip()] = val
                        item['attributes'] = updated


def record_item(s, doc, line, item, majority_keys=None, unit_reader=None, *, name_checked=False):
    cat = category(s, item.get('category'), doc_id=doc.id)
    attribute_errors = {}
    attrs, unknown, issues, issue_fields = {}, [], [], []
    majority_keys = majority_keys or set()
    if item.get('validation_error'):
        issues.append(str(item['validation_error']))
        issue_fields.append('evidence')

    if not name_checked:
        verify_scan_identity(item, unit_reader, (doc.details or {}).get('ocr'))

    normalized_fields = set()
    if norm(cat.name) in ('смартфоны', 'смартфон', 'мобильные телефоны') and item.get('llm_extraction'):
        phone_fields = definitions(s, cat)
        diagonal = next((a.name for a in phone_fields if a.dtype in ('number', 'integer')
                         and norm(a.unit) in ('дюйм', 'дюймы')
                         and norm(a.name) in ('экран', 'диагональ экрана', 'диагональ дисплея')),
                        'Диагональ экрана')
        display = next((a.name for a in phone_fields if a.dtype == 'string' and
                        (a.key == 'display_type' or norm(a.name) == 'тип экрана')), 'Тип экрана')
        original = item.get('attributes') or {}
        normalized = normalize_phone_attributes(original, diagonal, display)
        normalized_fields = {key for key, value in original.items() if normalized.get(key) != value}
        item['attributes'] = normalized

    if unit_reader and (doc.details or {}).get('ocr'):
        from .structured_extraction import AttributeValue
        from .normalization import UNITS
        pending_units = []
        for raw in (item.get('llm_extraction') or {}).get('attributes', []):
            attr = AttributeValue.model_validate(raw)
            if attr.name.strip() in normalized_fields:
                continue
            if not attr.unit:
                ambiguous = re.fullmatch(r'(\d+[.,]\d+)\s+(\d)', attr.value.strip())
                if ambiguous:
                    attr = attr.model_copy(update={'value': ambiguous[1], 'unit': ambiguous[2]})
            if not attr.unit or not re.fullmatch(r'\d+(?:[.,]\d+)?', attr.value.strip()):
                continue
            field = resolve(s, cat, attr.name)
            expected = field.unit if field else None
            unit = unit_key(attr.unit)
            if expected:
                target_unit = unit_key(expected)
                if unit == target_unit or unit in UNITS and target_unit in UNITS and UNITS[unit][0] == UNITS[target_unit][0]:
                    continue
            elif unit in UNITS or unit in {'%', '°', '°c', 'шт', 'шт.'}:
                continue
            confirmed, crop = unit_reader.read(item.get('page'), item.get('evidence'), attr, expected, item.get('name'))
            name = attr.name.strip()
            pending_units.append((attr, field, expected, name, confirmed, crop))
        repairs = {}
        for attr, _, _, name, confirmed, crop in pending_units:
            if not confirmed and crop:
                repairs.setdefault(crop, []).append((name, attr.value))
        verified = {}
        if repairs and (client := _vision_client()):
            for crop, measurements in repairs.items():
                fields = ', '.join(f'«{name}» со значением {value}' for name, value in measurements)
                repaired = _try_vision_repair(client, base64.b64decode(crop),
                                             f"Определи точные единицы измерения для {fields}")
                if repaired:
                    verified[crop] = {norm(a.name): a.unit.strip() for a in repaired.attributes if a.unit}
        for attr, field, expected, name, confirmed, crop in pending_units:
            confirmed = confirmed or verified.get(crop, {}).get(norm(name))
            if confirmed:
                item['attributes'][name] = attr.value + ' ' + confirmed
            else:
                token = field.key if field else 'unit:' + name
                attribute_errors[token] = dict(name=name, value='', number=attr.value, unit=expected, crop=crop)
                issues.append(f'{name}: проверьте единицу после {attr.value}')
                issue_fields.append('attributes')
                item['attributes'].pop(name, None)

    for key, value in (item.get('attributes') or {}).items():
        if value is None or value == '':
            continue
        cat_attrs = definitions(s, cat)
        definition = resolve(s, cat, key)
        # «Чаша: сферическая» describes shape, not the numeric volume alias «чаша».
        if not item.get('llm_extraction') and definition and definition.key == 'bowl_l' and norm(key) == 'чаша' and infer(value)[0] == 'string':
            key = 'Описание чаши'
            definition = resolve(s, cat, key)
        if definition:
            try:
                v = typed(value, definition.dtype, definition.unit)
                if v is not None:
                    attrs[definition.key] = v
                    _confirm_repeated_attribute(s, cat, definition)
            except ValueError as exc:
                crop = None
                if unit_reader:
                    source = (item.get('evidence') or '').splitlines()
                    anchors = [l for l in source if norm(key) in norm(l)]
                    readings, crop = unit_reader.fragment(item.get('page'), anchors)
                    candidates = set()
                    for reading in readings:
                        _, label, suffix = norm(reading).partition(norm(key))
                        if label:
                            try:
                                candidates.add(typed(suffix.lstrip(' :=').split(', ')[0], definition.dtype, definition.unit))
                            except ValueError:
                                pass
                    if len(candidates) == 1:
                        attrs[definition.key] = candidates.pop()
                        continue
                issues.append(f'{definition.name} — {exc}')
                issue_fields.append('attributes')
                attribute_errors[definition.key] = {'name': definition.name, 'unit': definition.unit, 'value': value, 'crop': crop}
            continue

        # 1. High-similarity match inside the same category.
        best_attr, best_score = _similar_attribute(cat_attrs, key)
        if best_attr and best_score >= 0.85:
            try:
                v = typed(value, best_attr.dtype, best_attr.unit)
                if v is not None:
                    attrs[best_attr.key] = v
                    best_attr.aliases = list(dict.fromkeys([*(best_attr.aliases or []), key]))
                    continue
            except ValueError:
                unknown.append((key, value))
                continue

        # 2. Standard vocabulary attribute (auto-bound quietly with Russian name & unit).
        vocab = None if item.get('llm_extraction') else _vocab_match(key, value)
        if vocab:
            v_key, v_name, v_dtype, v_unit, v_aliases = vocab
            try:
                v = typed(value, v_dtype, v_unit)
            except ValueError:
                unknown.append((key, value))
                continue
            existing_global = one(s, Attribute, key=v_key)
            if existing_global and (existing_global.dtype != v_dtype or norm(existing_global.unit) != norm(v_unit)):
                unknown.append((key, value))
                continue
            attr = define(s, cat, v_key, v_name, v_dtype, v_unit, [*v_aliases, key])
            cat.schema_version += 1
            if v is not None:
                attrs[attr.key] = v
            continue

        # 3. Globally known attribute with compatible type/unit.
        global_attr = next(
            (a for a in s.scalars(select(Attribute))
             if norm(key) in {norm(a.name), norm(a.key), *(norm(al) for al in (a.aliases or []))}),
            None,
        )
        if global_attr:
            try:
                v = typed(value, global_attr.dtype, global_attr.unit)
            except ValueError:
                unknown.append((key, value))
                continue
            if not s.get(Binding, (cat.id, global_attr.id)):
                add(s, Binding, category_id=cat.id, attribute_id=global_attr.id, schema_version=cat.schema_version)
                cat.schema_version += 1
                global_attr.aliases = list(dict.fromkeys([*(global_attr.aliases or []), key]))
                if (norm(cat.name), norm(key)) not in majority_keys:
                    notify(
                        s,
                        'attribute_added',
                        f'Характеристика «{global_attr.name}» добавлена в категорию «{cat.name}»',
                        category_id=cat.id,
                        attribute_id=global_attr.id,
                        document_id=doc.id,
                    )
            if v is not None:
                attrs[global_attr.key] = v
            continue

        # 4. Brand-new attribute: auto-accept with Russian name unless critical conflict/ambiguity.
        dtype, unit = infer(value)
        crit = _attribute_critical_reason(key, value, dtype, unit, cat_attrs)
        if crit:
            if not _promote_repeated_candidate(s, cat, key, value, attrs):
                unknown.append((key, value))
            continue

        display_name = _display_attr_name(key)
        attr_key = canonical(display_name)
        existing_key = one(s, Attribute, key=attr_key)
        if existing_key and (existing_key.dtype != dtype or norm(existing_key.unit) != norm(unit)):
            attr_key = _unique_key(s, Attribute, f'{cat.key}_{display_name}')
        attr = define(s, cat, attr_key, display_name, dtype, unit, [key])
        cat.schema_version += 1
        v = typed(value, attr.dtype, attr.unit)
        if v is not None:
            attrs[attr.key] = v
        if (norm(cat.name), norm(key)) not in majority_keys:
            type_ru = TYPE_LABELS.get(dtype, dtype)
            unit_part = f', {unit}' if unit else ''
            notify(
                s,
                'attribute_added',
                f'Автоматически добавлена характеристика «{display_name}» ({type_ru}{unit_part}) в категорию «{cat.name}»',
                category_id=cat.id,
                attribute_id=attr.id,
                document_id=doc.id,
                details={'attribute_name': display_name, 'dtype': dtype, 'unit': unit},
            )

    product = add(
        s,
        Product,
        category_id=cat.id,
        name=item.get('name') or 'Без названия',
        brand=item.get('brand'),
        model=item.get('model'),
        attrs=attrs,
        schema_version=cat.schema_version,
    )
    for key, value in unknown:
        add(s, Candidate, name=key, value=value, product_id=product.id, document_id=doc.id)

    price = rate = total = None
    currency = item.get('currency')
    crops = {}
    if unit_reader and not currency:
        price_lines = _price_lines(item.get('evidence'))
        readings, crops['currency'] = unit_reader.fragment(
            item.get('page'), price_lines, product_name=item.get('name'), price=item.get('price')
        )
        currency_patterns = (
            (r'₽|\b(?:руб\.?|rub)\b', 'RUB'),
            (r'\busd\b|\$\s*\d|\d[\d\s.,]*\$', 'USD'),
            (r'\beur\b|€\s*\d|\d[\d\s.,]*€', 'EUR'),
            (r'\bcny\b', 'CNY'),
        )
        found = {code for line in readings for pattern, code in currency_patterns if re.search(pattern, line, re.I)}
        # A Cyrillic ruble abbreviation directly after a monetary amount is corroborated
        # by a second, distinct amount on the page. A digit or Latin P alone is ambiguous.
        rub_mark = r'(\d[\d ]*[.,]\d{2})\s*р\.?(?=\s|$|[хx×])'
        page_amounts = set(re.findall(rub_mark, doc.text or '', re.I))
        if len(page_amounts) >= 2 and any(re.search(rub_mark, line, re.I) for line in readings):
            found.add('RUB')
        if len(found) == 1:
            currency = found.pop()
            crops.pop('currency', None)
        elif crops.get('currency') and (client := _vision_client()):
            repaired = _try_vision_repair(
                client, base64.b64decode(crops['currency']),
                f"Определи валюту цены {item.get('price') or ''} для товара {item.get('name') or ''}",
            )
            if repaired and repaired.currency:
                currency = repaired.currency
                crops.pop('currency', None)
    try:
        price = decimal_number(item.get('price'))
        if item.get('exchange_rate') is not None:
            rate = decimal_number(item['exchange_rate'])
        total = rubles(price, currency, rate)
    except ValueError as exc:
        issues.append(f'Цена или курс — {exc}')
        issue_fields.append('currency' if currency not in ('RUB', 'USD', 'EUR', 'CNY') else
                            'exchange_rate' if currency != 'RUB' and price is not None and price > 0 else 'price')
    if not item.get('validation_error'):
        pack = convert_pack_quantity(item.get('evidence'), item.get('quantity'), item.get('unit'),
                                     item.get('price'), item.get('line_total'))
        if pack:
            item.update(pack)
    if item.get('line_total') is not None and item.get('quantity') is not None:
        try:
            extended = decimal_number(item['line_total'])
            quantity = decimal_number(item['quantity'])
            if extended <= 0 or quantity <= 0:
                raise ValueError('Количество и сумма строки должны быть положительными')
            if price is None or abs(price * quantity - extended) > decimal_number('0.01'):
                suggestion = suggested_unit_price(extended, quantity, item.get('unit'))
                if suggestion is not None:
                    item['suggested_price'] = str(suggestion)
                    item['suggested_reason'] = f'Сумма {extended} / количество {quantity}'
                raise ValueError(f'Цена ({price}) × количество ({quantity}) не сходится с итогом строки ({extended})')
        except ValueError as exc:
            issues.append(str(exc))
            issue_fields.extend(['price', 'quantity', 'line_total'])
    if not item.get('name'):
        issues.append('Не распознано название товара')
        issue_fields.append('name')
    if not doc.supplier_id:
        issues.append(supplier_problem((doc.details or {}).get('supplier')) or 'Проверьте поставщика')
        issue_fields.append('supplier')
    if not item.get('evidence') and not item.get('validation_error'):
        issues.append('Не найдена исходная строка')
        issue_fields.append('evidence')
    if item.get('unit') and norm(item['unit']) not in PIECE_UNITS:
        issues.append('Проверьте единицу продажи')
        issue_fields.append('unit')

    if unit_reader and issue_fields:
        source = (item.get('llm_extraction') or {}).get('evidence') or item.get('evidence') or ''
        lines = [line.strip(' #|') for line in source.splitlines() if line.strip()]
        for problem in attribute_errors.values():
            if problem.get('crop'):
                continue
            anchors = [l for l in lines if norm(problem['name']) in norm(l)]
            _, problem['crop'] = unit_reader.fragment(
                item.get('page'), anchors, product_name=item.get('name'), price=item.get('price'), attr_name=problem['name']
            )
            if not problem.get('crop'):
                raw_crop = unit_reader.item_crop(item.get('page'), item.get('name'), price=item.get('price'))
                if raw_crop:
                    problem['crop'] = base64.b64encode(raw_crop).decode()
        for field in dict.fromkeys(issue_fields):
            if field in ('supplier', 'attributes') or crops.get(field):
                continue
            anchors = _price_lines(source) if field in ('price', 'quantity', 'line_total', 'currency', 'exchange_rate') else [item.get('name')]
            _, crops[field] = unit_reader.fragment(
                item.get('page'), anchors, product_name=item.get('name'), price=item.get('price')
            )
    avail_raw = norm(str(item.get('availability') or ''))
    avail_map = {
        'in_stock': (True, 'in_stock'), 'в наличии': (True, 'in_stock'), 'да': (True, 'in_stock'),
        'есть': (True, 'in_stock'), 'true': (True, 'in_stock'),
        'on_order': (False, 'on_order'), 'под заказ': (False, 'on_order'), 'на заказ': (False, 'on_order'),
        'out_of_stock': (False, 'out_of_stock'), 'нет': (False, 'out_of_stock'),
        'нет в наличии': (False, 'out_of_stock'), 'false': (False, 'out_of_stock'),
    }
    avail_bool, avail_status = avail_map.get(avail_raw, (None, None))
    offer = add(
        s,
        Offer,
        document_id=doc.id,
        product_id=product.id,
        line=line,
        price=price,
        currency=currency,
        rate=rate,
        price_rub=total,
        unit=item.get('unit') or 'шт',
        available=avail_bool,
        delivery_days=item.get('delivery_days'),
        evidence=item.get('evidence'),
        page=item.get('page') or 1,
        raw={**item, 'availability_status': avail_status, 'field_crops': crops, 'attribute_errors': attribute_errors, 'review_fields': list(dict.fromkeys(issue_fields))},
        status='review' if issues else 'valid',
    )
    if issues:
        add(s, Review, document_id=doc.id, offer_id=offer.id, reason=' · '.join(issues))


def refresh(s, doc):
    offers = list(s.scalars(select(Offer).where(Offer.document_id == doc.id)))
    pending = one(s, Review, document_id=doc.id, status='pending')
    doc.status = ('partial' if any(o.status == 'valid' for o in offers) else 'review') if pending else (
        'done' if any(o.status == 'valid' for o in offers) else 'rejected')


def compute_batch_majority(parsed_docs):
    """Identify attributes appearing in the majority of items per category across a batch."""
    cat_totals = Counter()
    attr_counts = defaultdict(Counter)
    for parsed in parsed_docs:
        for item in parsed.get('items') or []:
            c_name = norm(item.get('category') or '')
            if not c_name:
                continue
            cat_totals[c_name] += 1
            for k in (item.get('attributes') or {}):
                attr_counts[c_name][norm(k)] += 1
    majority = set()
    for c_name, total in cat_totals.items():
        if total < 2:
            continue
        for attr_name, count in attr_counts[c_name].items():
            if count >= 2 and count * 2 >= total:
                majority.add((c_name, attr_name))
    return majority


def process(s, doc_id, paid=False, majority_keys=None, *, offline_seed=False, prepared=None):
    doc = s.get(Document, doc_id)
    job = one(s, Job, document_id=doc.id)
    if doc.status in ('done', 'partial') and one(s, Offer, document_id=doc.id):
        return
    if prepared is None:
        job.attempts += 1
        job.stage, job.progress, doc.status, job.error = 'parsing', 15, 'processing', None
        s.commit()
    try:
        if prepared is not None:
            parsed = prepared
        elif offline_seed:
            from .parsing import parse_pdf
            parsed = parse_pdf(Path(doc.path), cache_dir=DATA / 'processed')
        else:
            from .structured_extraction import parse_quotation
            def save_text(text):
                doc.text = text
                job.stage, job.progress = 'extraction', 45
                s.commit()
            parsed = parse_quotation(Path(doc.path), on_text=save_text)
        doc.text = parsed.get('text', '')
        job.stage, job.progress = 'validation', 70
        s.commit()
        from .unit_ocr import UnitReader
        non_offer = parsed['document_type'] in ('other', 'non_commercial_offer')
        if non_offer:
            parsed = {**parsed, 'supplier': None, 'items': []}
        reader = UnitReader(doc.path) if not (offline_seed or non_offer) else None
        supplier = parsed.get('supplier')
        if reader and supplier_problem(supplier):
            anchors = [line.strip(' #') for line in doc.text.splitlines()
                       if (supplier and norm(supplier) in norm(line)) or 'поставщик' in norm(line)]
            readings, crop = reader.fragment(1, anchors or [supplier], raw_line=True)
            verified = set()
            for line in readings:
                candidate = line.split('|', 1)[0].split(':')[-1].strip()
                if not supplier_problem(candidate) and 'инн' not in norm(candidate):
                    verified.add(candidate)
            parsed['supplier_source'] = supplier
            inn = parsed.get('inn') or ''
            if re.fullmatch(r'\d{10}|\d{12}', inn) and inn in doc.text:
                existing = one(s, Supplier, inn=inn)
                if existing and not supplier_problem(existing.name):
                    verified.add(existing.name)
            if len(verified) == 1:
                parsed['supplier'] = verified.pop()
            else:
                if crop and (client := _vision_client()):
                    repaired = _try_vision_repair(
                        client, base64.b64decode(crop),
                        'Прочитай название поставщика (ООО, ИП, АО и т.д.) из шапки документа',
                    )
                    if repaired and repaired.supplier and not supplier_problem(repaired.supplier):
                        parsed['supplier'] = repaired.supplier.strip()
                        crop = None
                if crop:
                    parsed['supplier_crop'] = crop
        if not offline_seed:
            recover_declared_category(s, doc.text, parsed['items'])
        for item in parsed['items']:
            verify_scan_identity(item, reader, parsed.get('ocr'))
        doc.kind, doc.date, doc.valid_until = parsed['document_type'], parsed.get('document_date'), parsed.get('valid_until')
        doc.details = {k: v for k, v in parsed.items() if k not in ('text', 'items')}
        doc.supplier_id = None
        if not supplier_problem(parsed.get('supplier')):
            inn = re.sub(r'\D', '', parsed.get('inn') or '')
            inn = inn if len(inn) in (10, 12) else ''
            identity = inn or norm(parsed['supplier'])
            sup = find_supplier(s, parsed['supplier'], inn or None) or add(s, Supplier, identity=identity, name=parsed['supplier'], inn=inn or None, city=parsed.get('city'))
            doc.supplier_id = sup.id
        old_products = list(s.scalars(select(Offer.product_id).where(Offer.document_id == doc.id)))
        s.execute(delete(Notification).where(Notification.document_id == doc.id, Notification.kind == 'critical', Notification.status == 'unread'))
        s.execute(delete(Review).where(Review.document_id == doc.id))
        s.execute(delete(Candidate).where(Candidate.document_id == doc.id))
        s.execute(delete(Offer).where(Offer.document_id == doc.id))
        if old_products:
            s.execute(delete(Product).where(Product.id.in_(old_products)))
        for i, item in enumerate(parsed['items'], 1):
            record_item(s, doc, i, item, majority_keys=majority_keys, unit_reader=reader, name_checked=True)
        if not parsed['items'] and doc.kind not in ('other', 'non_commercial_offer'):
            problems = ['Не удалось подтвердить товарные строки. Проверьте документ.']
            if not doc.supplier_id:
                problems.append(supplier_problem(parsed.get('supplier')) or 'Проверьте поставщика')
            add(s, Review, document_id=doc.id, reason=' · '.join(problems))
        refresh(s, doc)
        if non_offer:
            job.error = 'Документ не является коммерческим предложением.'
        job.stage, job.progress, job.finished_at = doc.status, 100, datetime.now(timezone.utc).replace(tzinfo=None)
        add(s, Activity, document_id=doc.id, message=f'{doc.filename} · товарных строк: {len(parsed["items"])}')
        s.commit()
    except Exception as exc:
        s.rollback()
        doc, job = s.get(Document, doc_id), one(s, Job, document_id=doc_id)
        doc.status, job.stage = 'error', 'error'
        job.error = str(exc)[:600]
        s.commit()


def update_preparation(session_factory, doc_id, *, text=None, error=None):
    with session_factory() as s:
        doc = s.get(Document, doc_id)
        job = one(s, Job, document_id=doc_id)
        if error is not None:
            doc.status = job.stage = 'error'
            job.error = str(error)[:600]
        elif text is None:
            job.attempts += 1
            job.stage, job.progress, doc.status, job.error = 'parsing', 15, 'processing', None
        else:
            doc.text = text
            job.stage, job.progress = 'extraction', 45
        s.commit()


def publish_batch_document(session_factory, doc_id, parsed, attr_doc_counts):
    with session_factory() as s:
        process(s, doc_id, prepared=parsed)
        rows = s.execute(
            select(Product.category_id, Product.attrs)
            .join(Offer, Offer.product_id == Product.id)
            .where(Offer.document_id == doc_id)
        ).all()
        for cat_id, attrs in rows:
            for key in (attrs or {}):
                attr_doc_counts[(cat_id, key)].add(doc_id)
        majority_pairs = {pair for pair, docs_seen in attr_doc_counts.items() if len(docs_seen) >= 2}
        if majority_pairs:
            for notice in s.scalars(select(Notification).where(
                    Notification.kind == 'attribute_added', Notification.status == 'unread')):
                attr = s.get(Attribute, notice.attribute_id) if notice.attribute_id else None
                if attr and (notice.category_id, attr.key) in majority_pairs:
                    notice.status = 'read'
            s.commit()


async def process_batch_async(session_factory, doc_ids, pool):
    import httpx
    from .llm import LLMClient
    from .structured_extraction import parse_quotation_async, read_document

    with session_factory() as s:
        jobs = []
        for doc_id in doc_ids:
            doc = s.get(Document, doc_id)
            if doc.status not in ('done', 'partial') or not one(s, Offer, document_id=doc_id):
                jobs.append((doc_id, Path(doc.path)))
    if not jobs:
        return
    loop = asyncio.get_running_loop()
    queue = iter(jobs)
    pending = {}

    def submit_next():
        job = next(queue, None)
        if job is not None:
            doc_id, path = job
            pending[doc_id] = loop.run_in_executor(pool, read_document, path)

    first_id, first_path = next(queue)
    # Start the first document while the Windows workers import the PDF stack.
    pending[first_id] = asyncio.create_task(asyncio.to_thread(read_document, first_path))
    submit_next()
    attr_doc_counts = defaultdict(set)
    async with httpx.AsyncClient(timeout=70, follow_redirects=False) as http:
        for doc_id, _ in jobs:
            await asyncio.to_thread(update_preparation, session_factory, doc_id)
            reading = pending.pop(doc_id)
            try:
                text, ocr = await reading
            except Exception as exc:
                submit_next()
                await asyncio.to_thread(update_preparation, session_factory, doc_id, error=exc)
                continue
            submit_next()
            try:
                await asyncio.to_thread(update_preparation, session_factory, doc_id, text=text)
                client = LLMClient()
                if client.transport is None:
                    client.http = http
                parsed = await parse_quotation_async(client, text, ocr)
            except Exception as exc:
                await asyncio.to_thread(update_preparation, session_factory, doc_id, error=exc)
                continue
            try:
                await asyncio.to_thread(publish_batch_document, session_factory, doc_id, parsed, attr_doc_counts)
            except Exception as exc:
                await asyncio.to_thread(update_preparation, session_factory, doc_id, error=exc)


def process_batch(session_factory, doc_ids, paid=False):
    if len(doc_ids) == 1:
        with session_factory() as s:
            process(s, doc_ids[0], paid=paid)
    elif doc_ids:
        # PyMuPDF page and table reads are isolated in separate processes.
        with ProcessPoolExecutor(max_workers=2) as pool:
            asyncio.run(process_batch_async(session_factory, doc_ids, pool))
