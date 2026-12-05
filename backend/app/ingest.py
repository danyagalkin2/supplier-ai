import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select

from .db import (Activity, Attribute, Binding, Candidate, Category, Document, Job,
                 Notification, Offer, Product, Review, Supplier, DATA, ROOT)
from .normalization import canonical, decimal_number, infer, norm, rubles, stem_tokens, text_similarity, typed

VOCAB = json.loads((ROOT / 'backend/config/vocabulary.json').read_text())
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


def one(session, cls, **fields):
    return session.scalar(select(cls).filter_by(**fields))


def add(session, cls, **fields):
    obj = cls(**fields)
    session.add(obj)
    session.flush()
    return obj


def notify(s, kind, message, *, category_id=None, attribute_id=None, document_id=None, details=None):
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
    for stem, canonical_name in CATEGORY_STEMS.items():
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

    # Borderline match requires manual confirmation; clearly new categories auto-accept with notification.
    if best_cat and 0.65 <= best_score < 0.80:
        cat = add(s, Category, key=_unique_key(s, Category, raw), name=raw, status='pending')
        notify(
            s,
            'critical',
            f'Категория «{raw}» похожа на «{best_cat.name}» — подтвердите или объедините',
            category_id=cat.id,
            document_id=doc_id,
            details={'similar_to': best_cat.name, 'similar_id': best_cat.id},
        )
        return cat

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


def register(s, path, filename):
    with Path(path).open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    doc = one(s, Document, file_hash=digest)
    if doc:
        return doc, False
    doc = add(s, Document, filename=filename, file_hash=digest, path=str(Path(path).resolve()))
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


def record_item(s, doc, line, item, majority_keys=None):
    cat = category(s, item.get('category'), doc_id=doc.id)
    attrs, unknown, issues = {}, [], []
    majority_keys = majority_keys or set()
    if item.get('validation_error'):
        issues.append(str(item['validation_error']))

    for key, value in (item.get('attributes') or {}).items():
        if value is None or value == '':
            continue
        cat_attrs = definitions(s, cat)
        definition = resolve(s, cat, key)
        if definition:
            try:
                v = typed(value, definition.dtype, definition.unit)
                if v is not None:
                    attrs[definition.key] = v
            except ValueError as exc:
                issues.append(f'{definition.name} — {exc}')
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
        vocab = _vocab_match(key, value)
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
    try:
        price = decimal_number(item.get('price'))
        if item.get('exchange_rate') is not None:
            rate = decimal_number(item['exchange_rate'])
        total = rubles(price, currency, rate)
    except ValueError as exc:
        issues.append(f'Цена или курс — {exc}')
    if not item.get('name') or not doc.supplier_id or not item.get('evidence'):
        issues.append('Не подтверждены название, поставщик или исходная строка')
    if item.get('unit') and norm(item['unit']) not in ('шт', 'шт.', 'штука', 'ед', 'ед.'):
        issues.append('Проверьте единицу продажи')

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
        available={'да': True, 'нет': False, 'true': True, 'false': False}.get(norm(str(item.get('availability')))),
        delivery_days=item.get('delivery_days'),
        evidence=item.get('evidence'),
        page=item.get('page') or 1,
        raw=item,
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


def process(s, doc_id, paid=False, majority_keys=None):
    from .parsing import parse_pdf
    doc = s.get(Document, doc_id)
    job = one(s, Job, document_id=doc.id)
    if doc.status in ('done', 'partial') and one(s, Offer, document_id=doc.id):
        return
    job.attempts += 1
    job.stage, job.progress, doc.status, job.error = 'parsing', 15, 'processing', None
    s.commit()
    try:
        parsed = parse_pdf(Path(doc.path), cache_dir=DATA / 'processed')
        doc.text = parsed.get('text', '')
        if paid:
            from .paid import enrich
            parsed = enrich(doc, parsed, s)
        job.stage, job.progress = 'validation', 70
        s.commit()
        doc.kind, doc.date, doc.valid_until = parsed['document_type'], parsed.get('document_date'), parsed.get('valid_until')
        doc.details = {k: v for k, v in parsed.items() if k not in ('text', 'items')}
        if parsed.get('supplier'):
            inn = re.sub(r'\D', '', parsed.get('inn') or '')
            identity = inn if len(inn) in (10, 12) else norm(parsed['supplier'])
            sup = one(s, Supplier, identity=identity) or add(s, Supplier, identity=identity, name=parsed['supplier'], inn=inn or None, city=parsed.get('city'))
            doc.supplier_id = sup.id
        old_products = list(s.scalars(select(Offer.product_id).where(Offer.document_id == doc.id)))
        s.execute(delete(Notification).where(Notification.document_id == doc.id, Notification.kind == 'critical', Notification.status == 'unread'))
        s.execute(delete(Review).where(Review.document_id == doc.id))
        s.execute(delete(Candidate).where(Candidate.document_id == doc.id))
        s.execute(delete(Offer).where(Offer.document_id == doc.id))
        if old_products:
            s.execute(delete(Product).where(Product.id.in_(old_products)))
        for i, item in enumerate(parsed['items'], 1):
            record_item(s, doc, i, item, majority_keys=majority_keys)
        if not parsed['items'] and doc.kind not in ('other', 'non_commercial_offer'):
            add(s, Review, document_id=doc.id, reason='Не удалось подтвердить товарные строки. Проверьте документ.')
        refresh(s, doc)
        job.stage, job.progress, job.finished_at = doc.status, 100, datetime.now(timezone.utc).replace(tzinfo=None)
        add(s, Activity, document_id=doc.id, message=f'{doc.filename} · товарных строк: {len(parsed["items"])}')
        s.commit()
    except Exception as exc:
        s.rollback()
        doc, job = s.get(Document, doc_id), one(s, Job, document_id=doc_id)
        doc.status, job.stage = 'error', 'error'
        job.error = str(exc)[:600]
        s.commit()


def process_batch(session_factory, doc_ids, paid=False):
    """Process documents sequentially with live per-document progress updates."""
    attr_doc_counts = defaultdict(set)
    for doc_id in doc_ids:
        with session_factory() as s:
            process(s, doc_id, paid=paid)
            if len(doc_ids) > 1:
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
                    for n in s.scalars(select(Notification).where(Notification.kind == 'attribute_added', Notification.status == 'unread')):
                        attr = s.get(Attribute, n.attribute_id) if n.attribute_id else None
                        if attr and (n.category_id, attr.key) in majority_pairs:
                            n.status = 'read'
                    s.commit()
