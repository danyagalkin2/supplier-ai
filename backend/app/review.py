from sqlalchemy import select
from .db import Activity, Attribute, Candidate, Category, Document, Offer, Product, Review, Supplier
from .ingest import add, define, definitions, one, refresh, resolve
from .normalization import canonical, decimal_number, infer, norm, rubles, typed


def candidate_decision(s, cid, decision):
    c=s.get(Candidate,cid,with_for_update=True)
    if not c or c.status!='pending':
        raise ValueError('Кандидат уже рассмотрен или отсутствует')
    product=s.get(Product,c.product_id)
    cat=s.get(Category,product.category_id,with_for_update=True)
    action=decision.action
    if action not in ('approve','merge','reject'):
        raise ValueError('Неизвестное решение')
    if action!='reject':
        if action=='merge':
            attr=resolve(s,cat,decision.key)
            if not attr:
                raise ValueError('Выберите существующую характеристику категории')
        else:
            name=decision.name or c.name
            dtype,unit=infer(c.value)
            dtype=decision.dtype or dtype
            if dtype not in ('number','integer','boolean','string','enum'):
                raise ValueError('Неизвестный тип')
            key=decision.key or canonical(cat.key+' '+name)
            if not __import__('re').fullmatch('[a-z][a-z0-9_]{0,79}',key):
                raise ValueError('Ключ должен содержать латинские буквы, цифры или подчёркивание')
            attr=resolve(s,cat,name)
            if not attr and one(s,Attribute,key=key):
                raise ValueError('Ключ уже занят. Выберите объединение или другой ключ.')
            attr=attr or define(s,cat,key,name,dtype,decision.unit or unit,[c.name])
        cat.schema_version+=1
        attr.aliases=list(dict.fromkeys([*(attr.aliases or []),c.name]))
    # Apply a decision only to pending instances of the same meaning in this category.
    related=s.scalars(select(Candidate).join(Product).filter(Product.category_id==cat.id,Candidate.status=='pending'))
    for instance in related:
        if norm(instance.name)!=norm(c.name):
            continue
        if action!='reject':
            p=s.get(Product,instance.product_id)
            v=typed(instance.value,attr.dtype,attr.unit)
            p.attrs={**p.attrs, attr.key:v}
            p.schema_version=cat.schema_version
            instance.resolution=attr.key
        instance.status='rejected' if action=='reject' else 'approved'
    add(s,Activity,message=f'{cat.name} · {c.name} · {action}',document_id=c.document_id)


def category_decision(s,cid,decision):
    cat=s.get(Category,cid,with_for_update=True)
    if not cat or cat.status!='pending' or decision.action not in ('approve','reject'):
        raise ValueError('Проверьте статус категории')
    if decision.name:
        existing=one(s,Category,name=decision.name)
        if existing and existing.id!=cat.id:
            raise ValueError('Категория с таким названием уже есть')
        cat.aliases=list(dict.fromkeys([*(cat.aliases or []),cat.name]))
        cat.name=decision.name
    cat.status='active' if decision.action=='approve' else 'rejected'
    add(s,Activity,message=f'{cat.name} · {cat.status}')


def review_decision(s,rid,decision):
    r=s.get(Review,rid,with_for_update=True)
    if not r or r.status!='pending':
        raise ValueError('Запись отсутствует или уже рассмотрена')
    doc=s.get(Document,r.document_id)
    o=s.get(Offer,r.offer_id) if r.offer_id else None
    if decision.action=='reject':
        r.status='rejected'
        if o:
            o.status='rejected'
    elif decision.action=='approve' and o:
        p=s.get(Product,o.product_id)
        price=decimal_number(decision.price if decision.price is not None else o.price)
        curr=decision.currency or o.currency
        rate=decimal_number(decision.exchange_rate) if decision.exchange_rate is not None else o.rate
        total=rubles(price,curr,rate)
        if decision.supplier and not doc.supplier_id:
            sup=one(s,Supplier,identity=norm(decision.supplier)) or add(s,Supplier,identity=norm(decision.supplier),name=decision.supplier)
            doc.supplier_id=sup.id
        name=(decision.name or p.name).strip()
        if not doc.supplier_id or not name or name=='Без названия' or not o.evidence:
            raise ValueError('Нужны поставщик, название и исходная строка')
        p.name=name
        o.price,o.currency,o.rate,o.price_rub,o.status=price,curr,rate,total,'valid'
        r.status='approved'
    else:
        raise ValueError('Для документа без строк доступны повторное извлечение и отклонение')
    r.resolution=decision.model_dump(exclude_none=True)
    s.flush()
    refresh(s,doc)
    add(s,Activity,message=f'{doc.filename} · решение по проверке: {r.status}',document_id=doc.id)
