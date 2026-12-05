from decimal import Decimal
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.app.db import Attribute, Base, Candidate, Category, Notification, make_engine
from backend.app.normalization import canonical, rubles, typed
from backend.app.ingest import add, category, compute_batch_majority, define, record_item, Document, Offer, Product, Supplier
from backend.app.catalog import search

def test_decimal_units_and_missing():
    assert rubles('1 250,50 руб.','USD','95') == Decimal('118797.50')
    assert typed('600 мл','number','л') == .6
    assert typed(None,'boolean') is None
    assert typed(False,'boolean') is False
    assert typed(0,'integer') == 0
    with pytest.raises(ValueError):
        typed('200 Вт','number','л')
    with pytest.raises(ValueError):
        rubles('100','USD',None)


def test_strict_filters_and_unknown_terms():
    engine=make_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        cat=category(s,'Мультиварки','active')
        define(s,cat,'power_w','Мощность','number','Вт',['мощностью'])
        doc=add(s,Document,filename='fixture.pdf',path='fixture.pdf',file_hash='0'*64)
        for i,(attrs,price) in enumerate([({'power_w':800},1200),({'power_w':900},2100),({},500),({'power_w':950},1300)]):
            product=add(s,Product,name='P'+str(i),category_id=cat.id,attrs=attrs)
            add(s,Offer,document_id=doc.id,product_id=product.id,line=i,status='valid',price_rub=price)
        def names(q):
            return [o['name'] for o in search(s,'Мультиварки '+q)['results']]
        assert names('мощностью строго больше 800 Вт')==['P3','P1']
        assert names('мощностью от 800 Вт')==['P0','P3','P1']
        assert not names('с позолотой')
        assert not names("'; DROP TABLE offers")


def test_smartphone_synonyms_and_reversed_oled_filter():
    engine=make_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        cat=category(s,'Смартфоны','active')
        define(s,cat,'battery_mah','Ёмкость аккумулятора','integer','мАч',['аккумулятором'])
        define(s,cat,'camera_mp','Основная камера','integer','МП',['камерой'])
        define(s,cat,'storage_gb','Встроенная память','integer','ГБ',['встроенной памяти'])
        define(s,cat,'warranty_months','Гарантия','integer','мес',['гарантией'])
        define(s,cat,'display_type','Тип экрана','string',None,['экраном','экран'])
        doc=add(s,Document,filename='КП_0001_ДЕМО.pdf',path='fixture.pdf',file_hash='1'*64)
        for i,(name,attrs,price) in enumerate([
            ('Phone A',{'battery_mah':5500,'camera_mp':50,'storage_gb':512,
                        'warranty_months':12,'display_type':'OLED'},10000),
            ('Phone B',{'battery_mah':5000,'camera_mp':50,'storage_gb':256,
                        'warranty_months':24,'display_type':'LCD'},20000),
            ('Phone C',{'battery_mah':6000,'camera_mp':108,'storage_gb':512,
                        'warranty_months':12,'display_type':'OLED'},30000),
        ]):
            product=add(s,Product,name=name,model=name,category_id=cat.id,attrs=attrs)
            add(s,Offer,document_id=doc.id,product_id=product.id,line=i+1,status='valid',price_rub=price)

        assert [r['name'] for r in search(s,'Смартфоны с аккумулятором не ниже 5450 мА/ч и камерой выше 49 МП')['results']] == ['Phone A','Phone C']
        assert [r['name'] for r in search(s,'Смартфоны с объёмом встроенной памяти не ниже 511 Gb и ценой не превышающей 100000 рублей')['results']] == ['Phone A','Phone C']
        assert [r['name'] for r in search(s,'Смартфоны не дороже 15000 рублей и гарантией от 11 месяцев')['results']] == ['Phone A']
        oled=search(s,'Смартфоны топ-5 самых дорогих телефонов с OLED экраном')
        assert not oled['warnings']
        assert [r['name'] for r in oled['results']] == ['Phone C','Phone A']


def test_actual_only_and_undated_filtering():
    engine = make_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        cat = category(s, 'Чайники электрические', 'active')
        for label, fname, valid_until, price in [
            ('Expired', 'exp.pdf', '2026-11-01', 1000),
            ('Active', 'act.pdf', '2026-12-20', 1500),
            ('Undated', 'und.pdf', None, 1200),
        ]:
            doc = add(s, Document, filename=fname, path=fname, file_hash=label.ljust(64, '0'), valid_until=valid_until)
            prod = add(s, Product, name=label, category_id=cat.id, attrs={})
            add(s, Offer, document_id=doc.id, product_id=prod.id, line=1, status='valid', price_rub=price)
        s.commit()

        all_res = [r['name'] for r in search(s, 'Чайники', as_of='2026-12-05')['results']]
        assert all_res == ['Expired', 'Undated', 'Active']
        strict = [r['name'] for r in search(s, 'Чайники', actual_only=True, include_undated=False, as_of='2026-12-05')['results']]
        assert strict == ['Active']
        with_undated = [r['name'] for r in search(s, 'Чайники', actual_only=True, include_undated=True, as_of='2026-12-05')['results']]
        assert with_undated == ['Undated', 'Active']


def test_similarity_batch_majority_and_critical_conflicts():
    engine = make_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        base_cat = category(s, 'Чайники электрические', 'active')
        define(s, base_cat, 'power_w', 'Мощность', 'number', 'Вт', ['мощность'])
        # Similar category maps to existing active category without creating duplicate.
        assert category(s, 'Чайник электрический').id == base_cat.id
        # Borderline similar category is flagged as pending/critical for manual check.
        ambig = category(s, 'Чайники походные')
        assert ambig.status == 'pending'
        assert s.scalar(select(Notification).where(Notification.category_id == ambig.id, Notification.kind == 'critical')) is not None

        # Clean new category auto-accepts and uses Russian transliteration instead of field_.
        new_cat = category(s, 'Тостеры')
        assert new_cat.status == 'active'
        assert not canonical('Уровень шума').startswith('field_')

        sup = add(s, Supplier, identity='1234567890', name='ООО Тест')
        doc1 = add(s, Document, filename='1.pdf', path='1.pdf', file_hash='a' * 64, supplier_id=sup.id)
        doc2 = add(s, Document, filename='2.pdf', path='2.pdf', file_hash='b' * 64, supplier_id=sup.id)
        parsed = [
            {'items': [{'name': 'T1', 'category': 'Тостеры', 'price': '1000', 'currency': 'RUB', 'evidence': 'x',
                        'attributes': {'Слоты': '2', 'Автоцентрирование': 'да'}}]},
            {'items': [{'name': 'T2', 'category': 'Тостеры', 'price': '1200', 'currency': 'RUB', 'evidence': 'y',
                        'attributes': {'Слоты': '4'}}]},
        ]
        majority = compute_batch_majority(parsed)
        assert ('тостеры', 'слоты') in majority
        assert ('тостеры', 'автоцентрирование') not in majority
        record_item(s, doc1, 1, parsed[0]['items'][0], majority_keys=majority)
        record_item(s, doc2, 1, parsed[1]['items'][0], majority_keys=majority)

        # Majority field ('Слоты') is auto-added quietly; rare field ('Автоцентрирование') adds notification.
        unread_attrs = [n.attribute_id for n in s.scalars(select(Notification).where(Notification.kind == 'attribute_added'))]
        assert len(unread_attrs) == 1
        assert s.get(Attribute, unread_attrs[0]).name == 'Автоцентрирование'

        # Critical conflict: incompatible unit for existing power_w in Чайники goes to Candidate queue.
        doc3 = add(s, Document, filename='3.pdf', path='3.pdf', file_hash='c' * 64, supplier_id=sup.id)
        record_item(s, doc3, 1, {
            'name': 'Bad Kettle', 'category': 'Чайники электрические', 'price': '1000', 'currency': 'RUB', 'evidence': 'z',
            'attributes': {'Мощность прибора': '20 бар'},
        })
        cand = s.scalar(select(Candidate).where(Candidate.document_id == doc3.id))
        assert cand is not None and cand.status == 'pending'
    engine.dispose()
