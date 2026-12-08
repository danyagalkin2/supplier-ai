import re
import time
from datetime import date
from sqlalchemy import select
from .db import Attribute, Category, Document, Offer, Product, Supplier
from .ingest import CATEGORY_STEMS, VOCAB, definitions
from .normalization import UNITS, norm, typed, unit_key

OPS = {'строго больше':'gt','строго меньше':'lt','не ниже':'gte','не выше':'lte','не дороже':'lte',
       'не превышающей':'lte','не превышающая':'lte','не превышающую':'lte',
       'не дешевле':'gte','не меньше':'gte','не больше':'lte','не менее':'gte','не более':'lte',
       'минимум':'gte','максимум':'lte','больше':'gt','меньше':'lt','выше':'gt','ниже':'lt',
       'более':'gt','менее':'lt','дороже':'gt','дешевле':'lt','от':'gte','до':'lte',
       '>=':'gte','<=':'lte','>':'gt','<':'lt','=':'eq'}
NUMBER = r'\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?'
UNIT = r'(?:м\s*а\s*[·⋅/]?\s*ч|m\s*a\s*[·⋅]?\s*h)|мп|месяц(?:ев|а)?|мес\.?|мин\.?|квт|вт|мл|л|бар|дб|мм|см|гб|gb|тб|tb|рублей|рубля|рубли|руб\.?|₽|в'
NOISE = r'найди|найти|покажи|показать|подбери|подобрать|напиши|мне|нужн\w*|пожалуйста|пять|самых|самые|самый|дорог\w*|подешевле|дешев\w*|наиболее|экран\w*|объем\w*|объём\w*|представленн\w*|поставщик\w*|предложения|предложений|товары|товаров|топ\s*[-–]?\s*5|с|и|по|за|на|у|из|в|от|которых|электрическ\w*|печ\w*'


def attribute_labels_map(s):
    labels = {}
    for a in s.scalars(select(Attribute)):
        labels[a.key] = f'{a.name}, {a.unit}' if a.unit else a.name
    return labels


def category_patterns(category):
    terms = [norm(category.name), *(norm(alias) for alias in (category.aliases or []))]
    return [re.escape(term) for term in terms if term] + [
        re.escape(stem) + r'\w*' for stem, name in CATEGORY_STEMS.items() if name == category.name
    ]


def interpret(s, query):
    q = norm(query)
    categories = list(s.scalars(select(Category).where(Category.status=='active')))
    category, text = None,q
    for c in categories:
        for pattern in category_patterns(c):
            if re.search(r'\b(?:'+pattern+r')\b',q):
                if category and category.id != c.id:
                    return None,[],['Уточните одну категорию товаров']
                category=c
                text=re.sub(r'\b(?:'+pattern+r')\b',' ',text)
    if not category:
        return None,[],['Категория запроса отсутствует в активном каталоге']
    definitions_by_alias = {}
    conditions,warnings=[],[]
    equivalent_aliases = {}
    for a in definitions(s, category):
        aliases = {norm(label) for label in (a.name, a.key, *(a.aliases or []))}
        definition = (a.key, a.dtype, a.unit, a.name)
        for alias in aliases:
            definitions_by_alias[alias] = definition
        registered_unit = UNITS.get(unit_key(a.unit))
        if a.dtype not in ('number', 'integer') or not registered_unit:
            continue
        for _, dtype, unit, vocab_aliases in VOCAB.values():
            vocab_unit = UNITS.get(unit_key(unit))
            names = {norm(label) for label in vocab_aliases}
            if dtype in ('number', 'integer') and vocab_unit and vocab_unit[0] == registered_unit[0] and aliases & names:
                for alias in names:
                    equivalent_aliases.setdefault(alias, set()).add(definition)
    for alias, options in equivalent_aliases.items():
        if len(options) == 1:
            definitions_by_alias.setdefault(alias, next(iter(options)))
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
        if m['op'] and dtype not in ('number', 'integer'):
            warnings.append(f'«{label}» хранится как текст. Сравнение с числом недоступно.')
            return ' '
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
        labels = {norm(label) for label in (a.name, *(a.aliases or []))}
        vocab_labels = set()
        for _, dtype, _, aliases in VOCAB.values():
            known = {norm(alias) for alias in aliases}
            if dtype in ('string', 'enum') and labels & known:
                vocab_labels.update(known)
        for label in sorted(labels | vocab_labels, key=len, reverse=True):
            alias=re.escape(norm(label))
            m=re.search(r'\b'+alias+r'\b\s*(?:=|равно)?\s*([\w-]+)',text)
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
                    stored = next((stored for stored in existing if stored and norm(stored) == norm(value)), None)
                    if stored is None and label not in labels:
                        continue
                    value = stored if stored is not None else value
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


def product_words(value):
    return ' '.join(re.findall(r'[^\W_]+', norm(value)))


def product_scope(s, cat, query, proposed=None):
    """Match names and models from the catalog, with no brand or family dictionary."""
    query_words = product_words(query)
    matches = {}
    rows = s.execute(select(Product.id, Product.name, Product.model, Product.brand)
                     .where(Product.category_id == cat.id))
    for product_id, name, model, brand in rows:
        matches[product_id] = tuple(product_words(value) for value in (name, model, brand) if value)

    def matching_ids(term):
        return {key for key, labels in matches.items()
                if any(f' {term} ' in f' {label} ' for label in labels)}

    prefix = query_words.split()[:6]
    leading = []
    # A name such as GS3 or iPhone can lead the query instead of a category name.
    if prefix and re.search(r'[a-z0-9]', prefix[0]) and len(prefix[0]) >= 2:
        for index in range(len(prefix), 0, -1):
            term = ' '.join(prefix[:index])
            if matching_ids(term):
                leading = [term]
                break

    if proposed is not None:
        term = product_words(proposed)
        if not term or f' {term} ' not in f' {query_words} ':
            raise ValueError('Уточните название товара. Оно должно присутствовать в запросе.')
        names_category = any(re.fullmatch(pattern, norm(proposed)) for pattern in category_patterns(cat))
        if not names_category and term not in leading:
            leading.append(term)
    if not leading:
        return None, []
    product_ids = set.intersection(*(matching_ids(term) for term in leading))
    return product_ids, leading


def run_filters(s, cat, conditions, limit=5, descending=False, *, actual_only=False, include_undated=False, as_of=None, product_ids=None):
    registry={a.key:a for a in definitions(s,cat)}
    today = as_of or date.today().isoformat()
    stmt=offers_stmt().where(Category.id==cat.id,Category.status=='active',Offer.status=='valid',Offer.price_rub.is_not(None))
    if product_ids is not None:
        stmt = stmt.where(Product.id.in_(product_ids))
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
            raise ValueError(f'«{a.name}» хранится как текстовое или логическое поле. Сравнение с числом недоступно.'
                             if key in registry else 'Для этого фильтра недоступно сравнение с числом.')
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
    tie_break=(Document.filename,Offer.line)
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
