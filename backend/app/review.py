import re
from sqlalchemy import delete, select
from .db import Activity, Attribute, Binding, Candidate, Category, Document, Notification, Offer, Product, Review, Supplier
from .ingest import add, category, define, definitions, find_supplier, one, refresh, resolve, supplier_problem
from .normalization import canonical, decimal_number, infer, norm, rubles, stem_tokens, typed


def _mark_read(s, *, category_id=None, attribute_id=None, nid=None):
    stmt = select(Notification).where(Notification.status == 'unread')
    if nid is not None:
        stmt = stmt.where(Notification.id == nid)
    if category_id is not None:
        stmt = stmt.where(Notification.category_id == category_id)
    if attribute_id is not None:
        stmt = stmt.where(Notification.attribute_id == attribute_id)
    for n in s.scalars(stmt):
        n.status = 'read'


def candidate_decision(s, cid, decision):
    c = s.get(Candidate, cid, with_for_update=True)
    if not c or c.status != 'pending':
        raise ValueError('Кандидат уже рассмотрен или отсутствует')
    product = s.get(Product, c.product_id)
    cat = s.get(Category, product.category_id, with_for_update=True)
    action = decision.action
    if action not in ('approve', 'merge', 'reject'):
        raise ValueError('Неизвестное решение')
    if action != 'reject':
        if action == 'merge':
            attr = resolve(s, cat, decision.key)
            if not attr:
                raise ValueError('Выберите существующую характеристику категории')
        else:
            name = decision.name or c.name
            dtype, unit = infer(c.value)
            dtype = decision.dtype or dtype
            if dtype not in ('number', 'integer', 'boolean', 'string', 'enum'):
                raise ValueError('Неизвестный тип')
            key = decision.key or canonical(name)
            if not re.fullmatch('[a-z][a-z0-9_]{0,79}', key):
                raise ValueError('Ключ должен содержать латинские буквы, цифры или подчёркивание')
            attr = resolve(s, cat, name)
            if not attr and one(s, Attribute, key=key):
                if decision.key:
                    raise ValueError('Ключ уже занят. Выберите объединение или другой ключ.')
                key = canonical(cat.key + '_' + name)
                if one(s, Attribute, key=key):
                    raise ValueError('Ключ уже занят. Выберите объединение или другой ключ.')
            attr = attr or define(s, cat, key, name, dtype, decision.unit or unit, [c.name])
        cat.schema_version += 1
        attr.aliases = list(dict.fromkeys([*(attr.aliases or []), c.name]))
    # Apply a decision to all pending instances of the same attribute/stem group in this category.
    target_stems = tuple(stem_tokens(c.name))
    related = s.scalars(select(Candidate).join(Product).filter(Product.category_id == cat.id, Candidate.status == 'pending'))
    for instance in related:
        if norm(instance.name) != norm(c.name) and (not target_stems or tuple(stem_tokens(instance.name)) != target_stems):
            continue
        if action != 'reject':
            p = s.get(Product, instance.product_id)
            v = typed(instance.value, attr.dtype, attr.unit)
            p.attrs = {**p.attrs, attr.key: v}
            p.schema_version = cat.schema_version
            instance.resolution = attr.key
        instance.status = 'rejected' if action == 'reject' else 'approved'
    add(s, Activity, message=f'{cat.name} · {c.name} · {action}', document_id=c.document_id)


def category_decision(s, cid, decision):
    cat = s.get(Category, cid, with_for_update=True)
    if not cat:
        raise ValueError('Категория не найдена')
    action = decision.action
    if action in ('approve', 'reject'):
        if cat.status != 'pending':
            raise ValueError('Проверьте статус категории')
        if decision.name and decision.name.strip() != cat.name:
            new_name = decision.name.strip()
            existing = one(s, Category, name=new_name)
            if existing and existing.id != cat.id:
                raise ValueError('Категория с таким названием уже есть')
            cat.aliases = list(dict.fromkeys([*(cat.aliases or []), cat.name]))
            cat.name = new_name
        cat.status = 'active' if action == 'approve' else 'rejected'
        _mark_read(s, category_id=cat.id)
        add(s, Activity, message=f'{cat.name} · {cat.status}')
        return

    if action == 'rename':
        new_name = (decision.name or '').strip()
        if not new_name:
            raise ValueError('Укажите новое название категории')
        existing = one(s, Category, name=new_name)
        if existing and existing.id != cat.id:
            raise ValueError('Категория с таким названием уже есть')
        old_name = cat.name
        if new_name != old_name:
            cat.aliases = list(dict.fromkeys([*(cat.aliases or []), old_name]))
            cat.name = new_name
            cat.schema_version += 1
        cat.status = 'active'
        _mark_read(s, category_id=cat.id)
        add(s, Activity, message=f'Категория «{old_name}» переименована в «{new_name}»')
        return

    if action == 'merge':
        target_ref = (decision.key or decision.name or '').strip()
        target = next(
            (c for c in s.scalars(select(Category)) if c.id != cat.id and c.status != 'rejected'
             and (str(c.id) == target_ref or c.key == target_ref or norm(c.name) == norm(target_ref))),
            None,
        )
        if not target:
            raise ValueError('Выберите целевую категорию для объединения')
        for prod in s.scalars(select(Product).where(Product.category_id == cat.id)):
            prod.category_id = target.id
            prod.schema_version = target.schema_version
        for binding in s.scalars(select(Binding).where(Binding.category_id == cat.id)):
            if not s.get(Binding, (target.id, binding.attribute_id)):
                add(s, Binding, category_id=target.id, attribute_id=binding.attribute_id, schema_version=target.schema_version)
        s.execute(delete(Binding).where(Binding.category_id == cat.id))
        target.aliases = list(dict.fromkeys([*(target.aliases or []), cat.name, *(cat.aliases or [])]))
        target.status = 'active'
        target.schema_version += 1
        old_name = cat.name
        cat.status = 'rejected'
        _mark_read(s, category_id=cat.id)
        add(s, Activity, message=f'Категория «{old_name}» объединена с «{target.name}»')
        return

    raise ValueError('Неизвестное действие для категории')


def attribute_decision(s, cat_id, attr_key, decision):
    cat = s.get(Category, cat_id, with_for_update=True)
    if not cat:
        raise ValueError('Категория не найдена')
    attr = one(s, Attribute, key=attr_key)
    if not attr or not s.get(Binding, (cat.id, attr.id)):
        raise ValueError('Характеристика не привязана к этой категории')
    action = decision.action
    if action in ('rename', 'approve'):
        new_name = (decision.name or attr.name).strip()
        if not new_name:
            raise ValueError('Укажите название характеристики')
        new_dtype = decision.dtype or attr.dtype
        if new_dtype not in ('number', 'integer', 'boolean', 'string', 'enum'):
            raise ValueError('Неизвестный тип')
        new_unit = decision.unit.strip() if decision.unit is not None else attr.unit
        new_unit = new_unit or None
        if new_name != attr.name:
            attr.aliases = list(dict.fromkeys([*(attr.aliases or []), attr.name]))
            attr.name = new_name
        if new_dtype != attr.dtype or norm(new_unit) != norm(attr.unit):
            for p in s.scalars(select(Product).where(Product.category_id == cat.id)):
                if attr.key in (p.attrs or {}):
                    v = typed(p.attrs[attr.key], new_dtype, new_unit)
                    p.attrs = {**p.attrs, attr.key: v}
            attr.dtype = new_dtype
            attr.unit = new_unit
        cat.schema_version += 1
        _mark_read(s, category_id=cat.id, attribute_id=attr.id)
        add(s, Activity, message=f'{cat.name} · характеристика «{attr.name}» обновлена')
        return

    if action == 'merge':
        target = resolve(s, cat, decision.key or '')
        if not target or target.id == attr.id:
            raise ValueError('Выберите другую существующую характеристику категории')
        for p in s.scalars(select(Product).where(Product.category_id == cat.id)):
            if attr.key in (p.attrs or {}):
                new_attrs = dict(p.attrs)
                raw_val = new_attrs.pop(attr.key)
                if target.key not in new_attrs:
                    v = typed(raw_val, target.dtype, target.unit)
                    if v is not None:
                        new_attrs[target.key] = v
                p.attrs = new_attrs
                p.schema_version = cat.schema_version + 1
        target.aliases = list(dict.fromkeys([*(target.aliases or []), attr.name, *(attr.aliases or [])]))
        s.execute(delete(Binding).where(Binding.category_id == cat.id, Binding.attribute_id == attr.id))
        cat.schema_version += 1
        _mark_read(s, category_id=cat.id, attribute_id=attr.id)
        add(s, Activity, message=f'{cat.name} · «{attr.name}» объединена с «{target.name}»')
        return

    if action == 'reject':
        s.execute(delete(Binding).where(Binding.category_id == cat.id, Binding.attribute_id == attr.id))
        for p in s.scalars(select(Product).where(Product.category_id == cat.id)):
            if attr.key in (p.attrs or {}):
                new_attrs = dict(p.attrs)
                new_attrs.pop(attr.key, None)
                p.attrs = new_attrs
        cat.schema_version += 1
        _mark_read(s, category_id=cat.id, attribute_id=attr.id)
        add(s, Activity, message=f'{cat.name} · характеристика «{attr.name}» удалена')
        return

    raise ValueError('Неизвестное действие для характеристики')


def acknowledge_notifications(s, nid=None):
    _mark_read(s, nid=nid)


def _recognition_block(offer, product, labels):
    raw = offer.raw or {}
    fields_to_check = set(raw.get('review_fields') or ()) if offer.status == 'review' else set()
    status = {'valid': 'Проверено', 'review': 'Нужна проверка', 'rejected': 'Отклонено'}.get(offer.status, offer.status)
    lines = [f'Итог позиции {offer.line} · {status}']
    if offer.status == 'rejected':
        return '\n'.join(lines)

    def field(name, value, key):
        if key in fields_to_check:
            lines.append(f'{name}: требуется сверка' + (f' ({value})' if value is not None else ''))
        elif value is not None and value != '':
            lines.append(f'{name}: {value}')

    field('Товар', product.name, 'name')
    field('Модель', product.model, 'model')
    field('Бренд', product.brand, 'brand')
    currency = offer.currency
    price = format(offer.price.normalize(), 'f') if offer.price is not None else None
    if price is not None and currency and 'currency' not in fields_to_check:
        price += ' ' + currency
    field('Цена за единицу', price, 'price')
    if 'currency' in fields_to_check:
        field('Валюта', currency, 'currency')
    elif offer.price_rub is not None and currency != 'RUB' and not fields_to_check & {'price', 'exchange_rate'}:
        lines.append(f'Цена в рублях: {offer.price_rub} ₽')
    field('Количество', raw.get('quantity'), 'quantity')
    if raw.get('package_quantity') and raw.get('units_per_package'):
        lines.append(f"В исходном КП: {raw['package_quantity']} {raw['package_unit']} по {raw['units_per_package']} шт.")
    field('Единица продажи', offer.unit, 'unit')
    field('Сумма строки', raw.get('line_total'), 'line_total')
    if offer.rate is not None or 'exchange_rate' in fields_to_check:
        field('Курс к рублю', offer.rate, 'exchange_rate')
    for key, value in (product.attrs or {}).items():
        label = labels.get(key, key)
        display = ('Да' if value else 'Нет') if isinstance(value, bool) else value
        lines.append(f'{label}: {display}')
    if 'attributes' in fields_to_check:
        for problem in (raw.get('attribute_errors') or {}).values():
            lines.append(f'{problem["name"]}: требуется сверка')
    return '\n'.join(lines)


def recognition_text(document, supplier, offers, labels):
    """Combine the page transcript and saved results without altering source evidence."""
    if document.status in ('queued', 'processing', 'new'):
        return None
    if document.status == 'error':
        return None
    source = (document.text or '').strip()
    pages = {}
    markers = list(re.finditer(r'^\[Страница (\d+)\][ \t]*$', source, re.M))
    if markers:
        for index, marker in enumerate(markers):
            start = 0 if index == 0 else marker.start()
            end = markers[index + 1].start() if index + 1 < len(markers) else len(source)
            pages[int(marker[1])] = source[start:end].strip()
    elif source:
        pages = {index: text.strip() for index, text in enumerate(source.split('\f'), 1)}

    blocks = {}
    for offer, product in offers:
        page_no = offer.page or 1
        pages.setdefault(page_no, f'[Страница {page_no}]')
        blocks.setdefault(page_no, []).append((offer.evidence, _recognition_block(offer, product, labels)))

    result = []
    if supplier:
        result.append(f'Поставщик после проверки: {supplier.name}')
    elif document.status in ('review', 'partial'):
        result.append('Поставщик: требуется сверка')
    for page_no, page in sorted(pages.items()):
        insertions = {}
        for evidence, block in blocks.get(page_no, ()):
            if evidence and page.count(evidence) == 1:
                end = page.index(evidence) + len(evidence)
            else:
                end = len(page)
            # Insert after the physical line, keeping any remaining source text intact.
            line_end = page.find('\n', end)
            insertions.setdefault(len(page) if line_end < 0 else line_end, []).append(block)
        start = 0
        parts = []
        for end, notes in sorted(insertions.items()):
            parts.append(page[start:end].strip())
            parts.extend(notes)
            start = end
        parts.append(page[start:].strip())
        result.append('\n\n'.join(filter(None, parts)))
    return '\n\n'.join(filter(None, result))


def review_attributes(s, offer, product, reason):
    raw = offer.raw or {}
    if 'attribute_errors' in raw:
        return raw['attribute_errors']
    cat = s.get(Category, product.category_id)
    errors = {}
    for key, value in (raw.get('attributes') or {}).items():
        attr = resolve(s, cat, key)
        if attr and attr.name + ' —' in reason:
            errors[attr.key] = {'name': attr.name, 'unit': attr.unit, 'value': (product.attrs or {}).get(attr.key, value)}
    return errors


def review_decision(s, rid, decision):
    r = s.get(Review, rid, with_for_update=True)
    if not r or r.status != 'pending':
        raise ValueError('Запись отсутствует или уже рассмотрена')
    doc = s.get(Document, r.document_id)
    o = s.get(Offer, r.offer_id) if r.offer_id else None
    if decision.action == 'reject':
        r.status = 'rejected'
        if o:
            o.status = 'rejected'
    elif decision.action == 'approve' and o:
        p = s.get(Product, o.product_id)
        price = decimal_number(decision.price if decision.price is not None else o.price)
        curr = decision.currency or o.currency
        rate = decimal_number(decision.exchange_rate) if decision.exchange_rate is not None else o.rate
        total = rubles(price, curr, rate)
        if 'line_total' in (o.raw or {}).get('review_fields', []):
            quantity = decimal_number(decision.quantity or o.raw['quantity'])
            extended = decimal_number(decision.line_total or o.raw['line_total'])
            if quantity <= 0 or abs(price * quantity - extended) > decimal_number('0.01'):
                raise ValueError('Цена за единицу × количество должна совпасть с суммой строки')
            o.raw = {**o.raw, 'quantity': str(quantity), 'line_total': str(extended)}
        if decision.supplier:
            sup_name = decision.supplier.strip()
            if supplier_problem(sup_name):
                raise ValueError(supplier_problem(sup_name))
            if sup_name and (not doc.supplier_id or norm(s.get(Supplier, doc.supplier_id).name) != norm(sup_name)):
                sup = find_supplier(s, sup_name) or add(s, Supplier, identity=norm(sup_name), name=sup_name)
                doc.supplier_id = sup.id
        name = (decision.name or p.name).strip()
        evidence = (decision.evidence or o.evidence or '').strip()
        if evidence and ' '.join(evidence.split()) not in ' '.join((doc.text or '').split()):
            raise ValueError('Фрагмент должен совпадать с распознанным текстом документа')
        if not doc.supplier_id or not name or name == 'Без названия' or not evidence:
            raise ValueError('Нужны поставщик, название и исходная строка')
        corrections = {}
        for key, problem in review_attributes(s, o, p, r.reason).items():
            attr = resolve(s, s.get(Category, p.category_id), key)
            if 'number' in problem:
                unit = decision.attributes.get(key, '').strip()
                if not unit or len(unit) > 30:
                    raise ValueError(f'Укажите единицу: {problem["name"]}')
                cat = s.get(Category, p.category_id)
                attr = attr or resolve(s, cat, problem['name'])
                if not attr:
                    from .ingest import _unique_key
                    attr = define(s, cat, _unique_key(s, Attribute, problem['name']), problem['name'], 'number', problem.get('unit') or unit)
                    cat.schema_version += 1
                corrections[attr.key] = typed(problem['number'] + ' ' + unit, attr.dtype, attr.unit)
                continue
            if not attr or not decision.attributes.get(key, '').strip():
                raise ValueError(f'Укажите значение: {problem["name"]}')
            corrections[key] = typed(decision.attributes[key], attr.dtype, attr.unit)
        p.attrs = {**(p.attrs or {}), **corrections}
        p.name = name
        o.evidence = evidence
        if decision.unit and decision.unit.strip():
            o.unit = decision.unit.strip()
        o.price, o.currency, o.rate, o.price_rub, o.status = price, curr, rate, total, 'valid'
        r.status = 'approved'
    elif decision.action == 'approve' and not o:
        price = decimal_number(decision.price)
        curr = decision.currency or 'RUB'
        rate = decimal_number(decision.exchange_rate) if decision.exchange_rate is not None else None
        total = rubles(price, curr, rate)
        sup_name = (decision.supplier or '').strip()
        if sup_name:
            if supplier_problem(sup_name):
                raise ValueError(supplier_problem(sup_name))
            sup = find_supplier(s, sup_name) or add(s, Supplier, identity=norm(sup_name), name=sup_name)
            doc.supplier_id = sup.id
        name = (decision.name or '').strip()
        if not doc.supplier_id or not name:
            raise ValueError('Укажите наименование товара, поставщика и цену')
        cat = category(s, decision.key or name, doc_id=doc.id)
        prod = add(s, Product, category_id=cat.id, name=name, attrs={}, schema_version=cat.schema_version)
        next_line = (max((row.line for row in s.scalars(select(Offer).where(Offer.document_id == doc.id))), default=0) + 1)
        evidence = (doc.text or '').strip()[:500] or name
        add(s, Offer, document_id=doc.id, product_id=prod.id, line=next_line, price=price, currency=curr,
            rate=rate, price_rub=total, unit='шт', evidence=evidence, page=1, status='valid', raw={'manual': True})
        r.status = 'approved'
    else:
        raise ValueError('Укажите действие для проверки')
    r.resolution = decision.model_dump(exclude_none=True)
    s.flush()
    refresh(s, doc)
    add(s, Activity, message=f'{doc.filename} · решение по проверке: {r.status}', document_id=doc.id)
