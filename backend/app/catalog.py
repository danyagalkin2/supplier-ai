import re
import time
from datetime import date
from sqlalchemy import select
from .db import Attribute, Category, Document, Offer, Product, Supplier
from .ingest import CATEGORY_STEMS, definitions
from .normalization import norm, typed

OPS = {'строго больше':'gt','строго меньше':'lt','не ниже':'gte','не выше':'lte','не дороже':'lte',
       'не превышающей':'lte','не превышающая':'lte','не превышающую':'lte',
       'не дешевле':'gte','не меньше':'gte','не больше':'lte','не менее':'gte','не более':'lte',
       'минимум':'gte','максимум':'lte','больше':'gt','меньше':'lt','выше':'gt','ниже':'lt',
       'более':'gt','менее':'lt','дороже':'gt','дешевле':'lt','от':'gte','до':'lte',
       '>=':'gte','<=':'lte','>':'gt','<':'lt','=':'eq'}
NUMBER = r'\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?'
UNIT = r'м(?:а/ч|ач)|мп|месяц(?:ев|а)?|мес\.?|мин\.?|квт|вт|мл|л|бар|дб|мм|см|гб|gb|тб|tb|рублей|рубля|рубли|руб\.?|₽|в'
NOISE = r'найди|найти|покажи|показать|подбери|подобрать|напиши|мне|нужн\w*|пожалуйста|пять|самых|самые|самый|дорог\w*|подешевле|дешев\w*|наиболее|экран\w*|объем\w*|объём\w*|представленн\w*|поставщик\w*|предложения|предложений|товары|товаров|топ\s*[-–]?\s*5|с|и|по|за|на|у|из|в|от|которых|электрическ\w*|печ\w*'


def attribute_labels_map(s):
    labels = {}
    for a in s.scalars(select(Attribute)):
        labels[a.key] = f'{a.name}, {a.unit}' if a.unit else a.name
    return labels


def interpret(s, query):
    q = norm(query)
    categories = list(s.scalars(select(Category).where(Category.status=='active')))
    category, text = None,q
    for c in categories:
        terms=[norm(c.name),*(norm(a) for a in (c.aliases or []))]
        patterns=[re.escape(x) for x in terms]+[stem+r'\w*' for stem,name in CATEGORY_STEMS.items() if name==c.name]
        for pattern in patterns:
            if re.search(r'\b(?:'+pattern+r')\b',q):
                if category and category.id != c.id:
                    return None,[],['Уточните одну категорию товаров']
                category=c
                text=re.sub(r'\b(?:'+pattern+r')\b',' ',text)
    if not category:
        return None,[],['Категория запроса отсутствует в активном каталоге']
    definitions_by_alias = {}
    conditions,warnings=[],[]
    for a in definitions(s,category):
        for alias in [a.name,a.key,*(a.aliases or [])]:
            definitions_by_alias[norm(alias)]=(a.key,a.dtype,a.unit,a.name)
    # Resolve an explicit brand against values actually present in this category.
    # Keeping it as a regular filter avoids treating brand names as fuzzy keywords.
    brands = s.scalars(select(Product.brand).where(Product.category_id==category.id,
                                                    Product.brand.is_not(None)).distinct())
    for brand in sorted(set(brands),key=len,reverse=True):
        match = re.search(r'(?<!\w)'+re.escape(norm(brand))+r'(?!\w)',text)
        if match:
            conditions.append({'attribute':'brand','operator':'eq','value':brand,'label':'Бренд','unit':None})
            text = text[:match.start()]+' '+text[match.end():]
            break
    for alias in ['цена','ценой','стоимостью','стоимость','цене']:
        definitions_by_alias[alias]=('price_rub','number',None,'Цена')
    aliases='|'.join(re.escape(k) for k in sorted(definitions_by_alias,key=len,reverse=True))
    ops='|'.join(re.escape(k) for k in sorted(OPS,key=len,reverse=True))
    pattern=re.compile(r'(?<!\w)(?P<key>'+aliases+r')\s*(?P<op>'+ops+r')?\s*(?P<num>'+NUMBER+r')\s*(?P<unit>'+UNIT+r')?(?!\w)')
    def condition(m):
        key,dtype,unit,label=definitions_by_alias[m['key']]
        raw=m['num']
        source_unit=m['unit']
        if source_unit and not (key=='price_rub' and (source_unit.startswith('руб') or source_unit=='₽')):
            raw+=source_unit
        try:
            value=typed(raw,dtype,unit)
        except ValueError as exc:
            warnings.append(f'{label} — {exc}')
            return ' '
        conditions.append({'attribute':key,'operator':OPS.get(m['op'],'eq'),'value':value,'label':label,'unit':unit})
        return ' '
    # Attach standalone money constraints to the price field.
    text=re.sub(r'(?<!\w)(не дороже|не дешевле|дороже|дешевле)\s+(?=\d)',r' цена \1 ',text)
    text=re.sub(r'(?<!\w)(от|до)\s+('+NUMBER+r')\s*(руб\w*|₽)',lambda m: m[0] if re.search(r'(цен\w*|стоимост\w*)\s*$',text[:m.start()]) else ' цена '+m[0],text)
    text=pattern.sub(condition,text)
    for a in definitions(s,category):
        if a.dtype not in ('boolean','string','enum'):
            continue
        if a.dtype=='boolean':
            for label in sorted([a.name,*(a.aliases or [])],key=len,reverse=True):
                alias=re.escape(norm(label))
                m=re.search(r'(?<!\w)(?P<neg>не\s+)?'+alias+r'(?!\w)',text)
                if m:
                    conditions.append(dict(attribute=a.key,operator='eq',value=not bool(m['neg']),label=a.name,unit=a.unit))
                    text=text[:m.start()]+' '+text[m.end():]
                    break
            continue
        for label in sorted([a.name,*(a.aliases or [])],key=len,reverse=True):
            alias=re.escape(norm(label))
            m=re.search(r'\b'+alias+r'\s*(?:=|равно)?\s*([\w-]+)',text)
            value_match=m[1] if m else None
            if not m and a.dtype in ('string','enum'):
                m=re.search(r'(?P<value>[\w-]+)\s+\b'+alias+r'\b',text)
                value_match=m['value'] if m else None
            if m:
                try:
                    value=typed(value_match,a.dtype,a.unit)
                except ValueError:
                    continue
                if a.dtype in ('string','enum'):
                    existing=s.scalars(select(Product.attrs[a.key].as_string()).where(
                        Product.category_id==category.id))
                    value=next((stored for stored in existing if norm(stored)==norm(value)),value)
                conditions.append(dict(attribute=a.key,operator='eq',value=value,label=a.name,unit=a.unit))
                text=text[:m.start()]+' '+text[m.end():]
                break
    text=re.sub(r'\b(?:'+NOISE+r')\b',' ',text)
    residual=re.sub(r'[\s,.;:?!«»\-]+',' ',text).strip()
    if residual:
        warnings.append('Не удалось проверить условие «'+residual+'». Уточните запрос.')
    return category, conditions, warnings


def offers_stmt():
    return select(Offer,Product,Category,Document,Supplier).join(Product,Product.id==Offer.product_id).join(
        Category,Category.id==Product.category_id).join(Document,Document.id==Offer.document_id).outerjoin(
        Supplier,Supplier.id==Document.supplier_id)


def serialize(row, attr_labels=None, as_of=None):
    o,p,c,d,sup=row
    today = as_of or date.today().isoformat()
    expired = bool(d.valid_until and d.valid_until < today)
    validity_status = 'expired' if expired else ('active' if d.valid_until else 'unknown')
    labels = {k: attr_labels[k] for k in (p.attrs or {}) if attr_labels and k in attr_labels}
    avail_status = (o.raw or {}).get('availability_status')
    if not avail_status:
        avail_status = 'in_stock' if o.available is True else ('on_order' if o.available is False and o.delivery_days else ('out_of_stock' if o.available is False else None))
    return dict(id=o.id,product_id=p.id,name=p.name,brand=p.brand,model=p.model,category=c.name,
                attributes=p.attrs,attribute_labels=labels,price_rub=str(o.price_rub) if o.price_rub is not None else None,
                price=str(o.price) if o.price is not None else None,currency=o.currency,
                exchange_rate=str(o.rate) if o.rate is not None else None,unit=o.unit,
                supplier=sup.name if sup else None,document_id=d.id,filename=d.filename,
                date=d.date,valid_until=d.valid_until,expired=expired,validity_status=validity_status,
                availability=o.available,availability_status=avail_status,delivery_days=o.delivery_days,evidence=o.evidence,page=o.page,line=o.line,status=o.status)


def run_filters(s, cat, conditions, limit=5, descending=False, *, actual_only=False, include_undated=False, as_of=None):
    registry={a.key:a for a in definitions(s,cat)}
    today = as_of or date.today().isoformat()
    stmt=offers_stmt().where(Category.id==cat.id,Category.status=='active',Offer.status=='valid',Offer.price_rub.is_not(None))
    if actual_only:
        if include_undated:
            stmt = stmt.where(Document.valid_until.is_(None) | (Document.valid_until >= today))
        else:
            stmt = stmt.where(Document.valid_until.is_not(None), Document.valid_until >= today)
    for f in conditions:
        key,op,value=f['attribute'],f['operator'],f['value']
        if key=='price_rub':
            col,dtype,unit=Offer.price_rub,'number',None
        elif key=='brand':
            col,dtype,unit=Product.brand,'string',None
        elif key in registry:
            a=registry[key]
            dtype,unit=a.dtype,a.unit
            expr=Product.attrs[key]
            if dtype in ('number','integer'):
                col=expr.as_float()
            elif dtype=='boolean':
                col=expr.as_boolean()
            else:
                col=expr.as_string()
        else:
            raise ValueError('Неизвестный атрибут')
        if value is None or op not in ('eq','neq','in','gt','gte','lt','lte','between'):
            raise ValueError('Недопустимый фильтр')
        if op not in ('eq','neq','in') and dtype not in ('number','integer'):
            raise ValueError('Оператор несовместим с типом')
        if op in ('in','between'):
            if not isinstance(value,list) or not 1<=len(value)<=30 or (op=='between' and len(value)!=2):
                raise ValueError('Проверьте список значений')
            values=[typed(x,dtype,unit) for x in value]
            criterion=col.in_(values) if op=='in' else col.between(*values)
        else:
            v=typed(value,dtype,unit)
            criterion={'eq':col.__eq__,'neq':col.__ne__,'gt':col.__gt__,'gte':col.__ge__,
                       'lt':col.__lt__,'lte':col.__le__}[op](v)
        stmt=stmt.where(criterion)
    order=Offer.price_rub.desc() if descending else Offer.price_rub.asc()
    # If prices tie, prefer the newer quotation; then keep a stable filename/line order.
    tie_break=(Document.date.desc().nullslast(),Document.filename,Offer.line)
    attr_labels = attribute_labels_map(s)
    return [serialize(r, attr_labels=attr_labels, as_of=today)
            for r in s.execute(stmt.order_by(order,*tie_break).limit(min(5,max(1,limit))))]


def search(session, query: str, limit=5, *, actual_only=False, include_undated=False, as_of=None):
    start=time.perf_counter()
    today = as_of or date.today().isoformat()
    cat,filters,warnings=interpret(session,query)
    descending=bool(re.search(r'\b(?:сам(?:ых|ые|ый)\s+)?дорог\w*\b|\bдороже\s+всего\b|\bнаиболее\s+дорог\w*\b',norm(query)))
    results=run_filters(
        session,cat,filters,limit,descending,
        actual_only=actual_only,include_undated=include_undated,as_of=today,
    ) if cat and not warnings else []
    return dict(category=cat.name if cat else None,filters=filters,warnings=warnings,results=results,
                as_of=today,actual_only=actual_only,include_undated=include_undated,
                seconds=round(time.perf_counter()-start,5))
