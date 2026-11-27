from decimal import Decimal
import pytest
from sqlalchemy.orm import Session
from backend.app.db import Base, make_engine
from backend.app.normalization import rubles, typed
from backend.app.ingest import add,category,define,Document,Offer,Product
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
