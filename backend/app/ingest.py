import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, delete

from .db import (ROOT, DATA, Activity, Attribute, Binding, Candidate, Category, Document,
                 Job, Offer, Product, Review, Supplier)
from .normalization import canonical, decimal_number, infer, norm, rubles, typed

VOCAB = json.loads((ROOT/'backend/config/vocabulary.json').read_text())


def one(session, cls, **fields):
    return session.scalar(select(cls).filter_by(**fields))


def add(session, cls, **fields):
    obj = cls(**fields)
    session.add(obj)
    session.flush()
    return obj


def definitions(s, cat):
    return list(s.scalars(select(Attribute).join(Binding).where(Binding.category_id==cat.id)))


def define(s, cat, key, name, dtype, unit=None, aliases=()):
    attr = one(s, Attribute, key=key)
    if attr is None:
        attr = add(s, Attribute, key=key, name=name, dtype=dtype, unit=unit, aliases=list(aliases))
    if not s.get(Binding,(cat.id,attr.id)):
        add(s, Binding, category_id=cat.id, attribute_id=attr.id, schema_version=cat.schema_version)
    return attr


def resolve(s, cat, name):
    return next((a for a in definitions(s,cat) if norm(name) in {
        norm(label) for label in [a.name,a.key,*(a.aliases or [])]}),None)


def category(s, name, status='pending'):
    name = (name or 'Категория не определена').strip()
    existing = next((c for c in s.scalars(select(Category)) if norm(c.name)==norm(name)),None)
    return existing or add(s,Category,key=canonical(name),name=name,status=status)


def register(s,path,filename):
    with Path(path).open('rb') as stream:
        digest = hashlib.file_digest(stream,'sha256').hexdigest()
    doc = one(s,Document,file_hash=digest)
    if doc:
        return doc,False
    doc = add(s,Document, filename=filename,file_hash=digest,path=str(Path(path).resolve()))
    add(s,Job,document_id=doc.id)
    return doc,True


def record_item(s, doc, line, item):
    cat = category(s,item.get('category'))
    attrs,unknown,issues = {},[],[]
    if item.get("validation_error"):
        issues.append(str(item["validation_error"]))
    for key,value in (item.get('attributes') or {}).items():
        definition = resolve(s,cat,key)
        if definition:
            try:
                v = typed(value, definition.dtype, definition.unit)
                if v is not None:
                    attrs[definition.key] = v
            except ValueError as exc:
                issues.append(f'{definition.name} — {exc}')
        elif value is not None:
            unknown.append((key,value))
    product = add(s,Product, category_id=cat.id,name=item.get('name') or 'Без названия',
                  brand=item.get('brand'),model=item.get('model'),attrs=attrs,schema_version=cat.schema_version)
    for key,value in unknown:
        add(s,Candidate, name=key,value=value,product_id=product.id,document_id=doc.id)
    price = rate = total = None
    currency = item.get('currency')
    try:
        price = decimal_number(item.get('price'))
        if item.get('exchange_rate') is not None:
            rate = decimal_number(item['exchange_rate'])
        total = rubles(price,currency,rate)
    except ValueError as exc:
        issues.append(f'Цена или курс — {exc}')
    if not item.get('name') or not doc.supplier_id or not item.get('evidence'):
        issues.append('Не подтверждены название, поставщик или исходная строка')
    if item.get('unit') and norm(item['unit']) not in ('шт','шт.','штука','ед','ед.'):
        issues.append('Проверьте единицу продажи')
    offer = add(s, Offer,document_id=doc.id,product_id=product.id,line=line,price=price,currency=currency,
                rate=rate,price_rub=total,unit=item.get('unit') or 'шт',available={'да':True,'нет':False,'true':True,'false':False}.get(norm(str(item.get('availability')))),
                delivery_days=item.get('delivery_days'),evidence=item.get('evidence'),page=item.get('page') or 1,
                raw=item,status='review' if issues else 'valid')
    if issues:
        add(s,Review,document_id=doc.id,offer_id=offer.id,reason=' · '.join(issues))


def refresh(s, doc):
    offers = list(s.scalars(select(Offer).where(Offer.document_id==doc.id)))
    pending = one(s,Review,document_id=doc.id,status='pending')
    doc.status = ('partial' if any(o.status=='valid' for o in offers) else 'review') if pending else (
        'done' if any(o.status=='valid' for o in offers) else 'rejected')


def process(s, doc_id, paid=False):
    from .parsing import parse_pdf
    doc = s.get(Document,doc_id)
    job = one(s,Job,document_id=doc.id)
    if doc.status in ('done','partial') and one(s,Offer,document_id=doc.id):
        return
    job.attempts += 1
    job.stage,job.progress,doc.status,job.error = 'parsing',15,'processing',None
    s.commit()
    try:
        parsed = parse_pdf(Path(doc.path),cache_dir=DATA/'processed')
        doc.text = parsed.get('text','')
        if paid:
            from .paid import enrich
            parsed = enrich(doc,parsed,s)
        job.stage,job.progress = 'validation',70
        s.commit()
        doc.kind,doc.date,doc.valid_until = parsed['document_type'],parsed.get('document_date'),parsed.get('valid_until')
        doc.details = {k:v for k,v in parsed.items() if k not in ('text','items')}
        if parsed.get('supplier'):
            inn = re.sub(r'\D','',parsed.get('inn') or '')
            identity = inn if len(inn) in (10,12) else norm(parsed['supplier'])
            sup = one(s,Supplier,identity=identity) or add(s,Supplier,identity=identity,name=parsed['supplier'],inn=inn or None,city=parsed.get('city'))
            doc.supplier_id = sup.id
        old_products = list(s.scalars(select(Offer.product_id).where(Offer.document_id==doc.id)))
        # Replace unreviewed derived rows only after the new extraction succeeded.
        s.execute(delete(Review).where(Review.document_id==doc.id))
        s.execute(delete(Candidate).where(Candidate.document_id==doc.id))
        s.execute(delete(Offer).where(Offer.document_id==doc.id))
        if old_products:
            s.execute(delete(Product).where(Product.id.in_(old_products)))
        for i,item in enumerate(parsed['items'],1):
            record_item(s,doc,i,item)
        if not parsed['items'] and doc.kind not in ('other','non_commercial_offer'):
            add(s,Review,document_id=doc.id,reason='Не удалось подтвердить товарные строки. Проверьте документ.')
        refresh(s,doc)
        job.stage,job.progress,job.finished_at = doc.status,100,datetime.now(timezone.utc).replace(tzinfo=None)
        add(s,Activity,document_id=doc.id,message=f'{doc.filename} · товарных строк: {len(parsed["items"])}')
        s.commit()
    except Exception as exc:
        s.rollback()
        doc,job=s.get(Document,doc_id),one(s,Job,document_id=doc_id)
        doc.status,job.stage='error','error'
        job.error=str(exc)[:600]
        s.commit()
