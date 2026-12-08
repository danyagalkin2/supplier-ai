import json
from decimal import Decimal

import httpx

from backend.app.llm import LLMClient
from backend.app.structured_extraction import Quotation, extract_document, read_document
from scripts.benchmark_extraction import repeat_comparison


def test_full_text_structured_repeated_calls_and_cost(tmp_path):
    document = {'document_type': 'offer', 'supplier': 'АО Тест', 'supplier_inn': None,
                'document_date': None, 'valid_until': None, 'items': [{
                    'name': 'Автомобиль Тест 1', 'category': 'Автомобили', 'brand': None,
                    'model': None, 'quantity': '2', 'unit': 'шт', 'line_total': None, 'unit_price': '123',
                    'currency': 'RUB', 'exchange_rate': None, 'availability': None, 'delivery_days': None,
                    'attributes': [{'name': 'Цвет', 'value': 'красный', 'unit': None}],
                    'page': 1, 'evidence': 'Автомобиль Тест 1 123 RUB'}]}
    requests = []
    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert 'Поставщик АО Тест' in payload['messages'][1]['content']
        assert payload['response_format']['json_schema']['schema'] == Quotation.model_json_schema()
        return httpx.Response(200, json={'id': 'test', 'usage': {'cost_rub': 0.00833782, 'prompt_tokens': 20, 'completion_tokens': 20},
             'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(document, ensure_ascii=False)}}]})
    client = LLMClient(tmp_path / 'ledger.sqlite', {'POLZA_API_KEY': 'fake'}, transport=httpx.MockTransport(respond))
    outputs = [extract_document(client, 'Поставщик АО Тест; автомобиль', run_id=str(i)) for i in range(5)]
    assert len(requests) == 5
    assert Decimal(client.status()['spent_usd']) == Decimal('0.0005')
    assert repeat_comparison(outputs)['pairwise_item_agreement'] == 1
    assert outputs[0].items[0].attributes[0].name == 'Цвет'


def test_demo_text_is_read_without_product_parser():
    text, ocr = read_document('demo/synthetic_documents/A-multiple.pdf')
    assert '[Страница 1]' in text
    assert 'Veya' in text
    assert not ocr


def test_quote_with_omitted_characteristic_and_wrong_price():
    from types import SimpleNamespace
    from backend.app.structured_extraction import source_excerpt
    page = 'Наименование: Luga R-40\nХарактеристики: Ширина 40 см\nЦена: 58 200 руб.'
    item = SimpleNamespace(page=1, name='Luga R-40', evidence='Наименование: Luga R-40\nЦена: 58 200 руб.')
    assert source_excerpt('[Страница 1]\n' + page, item) == page
    item.evidence = item.evidence.replace('58 200', '55 200')
    assert source_excerpt('[Страница 1]\n' + page, item) is None


def test_read_unit_requires_consistent_number_and_dimension():
    from backend.app.unit_ocr import choose_unit
    read = lambda lines: choose_unit(lines, 'объём двигателя', '1.6', 'л')
    assert read(['объём двигателя 1.6 n', 'объём двигателя 1,6 л']) == 'л'
    assert read(['объём двигателя 1.6 л', 'объём двигателя 1.6 мл']) is None
    assert read(['объём двигателя 1.6 л', 'объём двигателя 1.8 л']) is None
    assert read(['объём двигателя 1.6 n']) is None


def test_price_column_recovers_thousands_and_keeps_model_separate():
    from types import SimpleNamespace
    from backend.app.price_table import price_row
    source = '[Страница 1]\nНаименование | Бренд | Модель | Цена, руб\nПолотенце | А | М12 | 2 075'
    item = SimpleNamespace(page=1, name='Полотенце', brand='А', model='М122')
    assert price_row(source, item) == ('Полотенце | А | М12 | 2 075', '2075', 'М12', None, None)
    assert price_row(source + '\nПолотенце | А | М13 | 3 075', item) is None


def test_mismatched_total_requires_correction_before_approval():
    from sqlalchemy.orm import Session
    from sqlalchemy import select
    import pytest
    from backend.app import ingest
    from backend.app.db import Base, Document, Offer, Review, Supplier, make_engine
    from backend.app.main import Decision
    from backend.app.review import review_decision
    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        supplier = ingest.add(session, Supplier, name='АО Тест', identity='тест')
        doc = ingest.add(session, Document, filename='пример.pdf', path='/пример.pdf', file_hash='1',
                         supplier_id=supplier.id, text='Ткань по 160, 3 шт., сумма 480')
        ingest.record_item(session, doc, 1, dict(category='Текстиль', name='Ткань', currency='RUB',
                           price='60', quantity='3', line_total='480', evidence=doc.text, attributes={}))
        review = session.scalar(select(Review))
        offer = session.scalar(select(Offer))
        assert offer.raw['suggested_price'] == '160.00'
        with pytest.raises(ValueError, match='количество'):
            review_decision(session, review.id, Decision(action='approve', price='60'))
        review_decision(session, review.id, Decision(action='approve', price='160'))
        assert offer.status == 'valid'


def test_price_and_total_use_same_vat_basis():
    from types import SimpleNamespace
    from backend.app.price_table import price_row
    source = ('[Страница 1]\nНазвание | Цена без НДС | НДС, руб. | Цена с НДС | Кол-во | Сумма с НДС\n'
              'Образец | 3 825 | 765 | 4 590 | 2 | 9 180')
    row = price_row(source, SimpleNamespace(page=1, name='Образец', model=None, brand=None))
    assert row.price == '4590'
    assert Decimal(row.price) * Decimal(row.quantity) == Decimal(row.total.replace(' ', ''))


def test_supplier_and_notification_filters():
    from backend.app.ingest import supplier_problem, suspicious_name
    assert supplier_problem('000 "ОптТорг"') is not None
    assert supplier_problem('ИНН 7703789012') is not None
    assert supplier_problem('ООО') is not None
    assert supplier_problem('ООО "ОптТорг"') is None
    assert supplier_problem('ИП Васильев Д.С.') is None
    assert supplier_problem('АО «Пример»') is None
    assert not suspicious_name('Кофеварки')
    assert suspicious_name('27.51.51.110')
    assert suspicious_name('Модель123')


def test_okpd_category_is_dropped_or_recovered_from_label(tmp_path, monkeypatch):
    from backend.app import structured_extraction as ext
    pdf = tmp_path / 'sample.pdf'
    pdf.write_bytes(b'%PDF-1.4')
    raw_items = [{
        'name': 'Товар 1', 'category': '27.51.51.110', 'brand': None, 'model': None,
        'quantity': '1', 'unit': 'шт', 'line_total': None, 'unit_price': '100',
        'currency': 'RUB', 'exchange_rate': None, 'availability': None, 'delivery_days': None, 'attributes': [],
        'page': 1, 'evidence': 'Товар 1 100 руб.',
    }]
    monkeypatch.setattr(ext, 'read_document', lambda _: ('[Страница 1]\nТовар 1 100 руб.', False))
    monkeypatch.setattr(ext, 'extract_document', lambda *a, **kw: ext.Quotation.model_validate({
        'document_type': 'offer', 'supplier': 'ООО «Тест»', 'supplier_inn': None,
        'document_date': None, 'valid_until': None, 'items': raw_items,
    }))
    assert ext.parse_quotation(pdf)['items'][0]['category'] is None
    monkeypatch.setattr(ext, 'read_document', lambda _: (
        '[Страница 1]\nКатегория: Кофеварки (ОКПД2: 27.51.51.110)\nТовар 1 100 руб.', False))
    assert ext.parse_quotation(pdf)['items'][0]['category'] == 'Кофеварки'


def test_supplier_reread_uses_supplier_label_when_name_missing_and_review_fixes_unit(tmp_path, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    import pytest
    from backend.app import ingest, structured_extraction as ext, unit_ocr
    from backend.app.db import Base, Document, Job, Offer, Product, Review, make_engine
    from backend.app.main import Decision
    from backend.app.review import review_decision

    pdf = tmp_path / 'scan.pdf'
    pdf.write_bytes(b'%PDF-1.4')
    anchors_seen = []

    class FakeReader:
        def __init__(self, path):
            pass

        def fragment(self, number, anchors, raw_line=False, **kwargs):
            anchors_seen.append(list(anchors))
            return ['Поставщик: ИП Васильев Д.С.'], 'ZmFrZQ=='

        def read(self, page, evidence, attr, expected, product_name=None):
            return None, 'dW5pdA=='

    monkeypatch.setattr(unit_ocr, 'UnitReader', FakeReader)
    monkeypatch.setattr(ingest, '_vision_client', lambda: None)
    monkeypatch.setattr(ext, 'parse_quotation', lambda path, on_text=None: {
        'text': '[Страница 1]\nПоставщик: АМ Васильев\nТовар А мощность 800 n 1000 руб.',
        'ocr': True, 'document_type': 'offer', 'supplier': None, 'inn': None,
        'document_date': None, 'valid_until': None,
        'items': [{
            'name': 'Товар А', 'category': 'Бытовая техника', 'brand': None, 'model': None,
            'quantity': None, 'unit': 'шт', 'line_total': None, 'price': '1000',
            'currency': 'RUB', 'exchange_rate': None,
            'attributes': {'мощность': '800 n'},
            'evidence': 'Товар А мощность 800 n 1000 руб.', 'page': 1,
            'llm_extraction': {
                'name': 'Товар А', 'category': 'Бытовая техника', 'brand': None, 'model': None,
                'quantity': None, 'unit': 'шт', 'line_total': None, 'price': '1000',
                'currency': 'RUB', 'exchange_rate': None,
                'attributes': [{'name': 'мощность', 'value': '800', 'unit': 'n'}],
                'page': 1, 'evidence': 'Товар А мощность 800 n 1000 руб.',
            },
        }],
    })
    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        doc = ingest.add(session, Document, filename='scan.pdf', path=str(pdf), file_hash='h1')
        ingest.add(session, Job, document_id=doc.id)
        session.flush()
        ingest.process(session, doc.id)
        assert anchors_seen[0] == ['Поставщик: АМ Васильев']
        assert doc.details['supplier'] == 'ИП Васильев Д.С.'
        review = session.scalar(select(Review))
        offer = session.scalar(select(Offer))
        assert offer.raw['review_fields'] == ['attributes']
        assert 'unit:мощность' in offer.raw['attribute_errors']
        with pytest.raises(ValueError, match='единицу'):
            review_decision(session, review.id, Decision(action='approve'))
        review_decision(session, review.id, Decision(action='approve', attributes={'unit:мощность': 'Вт'}))
        product = session.get(Product, offer.product_id)
        assert offer.status == 'valid'
        assert product.attrs['moshchnost'] == 800.0


def test_deskew_recovers_tilt_angle_on_text_image():
    from PIL import Image, ImageDraw
    from backend.app.deskew import estimate_skew

    canvas = Image.new('RGB', (900, 700), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    for y in range(100, 580, 48):
        draw.rectangle((100, y, 780, y + 10), fill=(20, 20, 20))
    tilted = canvas.rotate(-2.4, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    measured = estimate_skew(tilted)
    assert 2.1 <= measured <= 2.7


def test_llm_categories_and_attributes_auto_accept_and_promote_after_three_occurrences():
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from backend.app import ingest
    from backend.app.catalog import search
    from backend.app.db import Base, Candidate, Category, Document, Notification, Product, Supplier, make_engine

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        sup = ingest.add(session, Supplier, name='ООО «Тест»', identity='1111111111')
        doc = ingest.add(session, Document, filename='a.pdf', path='/a.pdf', file_hash='a', supplier_id=sup.id, text='ok')
        for idx in range(1, 4):
            ingest.record_item(session, doc, idx, {
                'name': f'Мультиварка {idx}', 'category': 'Мультиварки', 'price': '5000', 'currency': 'RUB',
                'evidence': 'ok', 'attributes': {
                    'Мощность': '900 Вт',
                    '3D-нагрев': 'да',
                    'Мощность гриля': '800 Вт',
                },
                'llm_extraction': {'name': f'Мультиварка {idx}'},
            })
        cat = session.scalar(select(Category).where(Category.name == 'Мультиварки'))
        assert cat.status == 'active'
        # Clean attribute ('Мощность') is searchable immediately without Candidate approval.
        found = search(session, 'Мультиварки мощность 900 Вт')
        assert len(found['results']) == 3
        # Suspicious attribute ('3D-нагрев') notification is auto-cleared after 3rd occurrence.
        unread_3d = list(session.scalars(select(Notification).where(Notification.status == 'unread', Notification.kind == 'attribute_added')))
        assert unread_3d == []
        # Borderline-similar attribute ('Мощность гриля') auto-promotes on 3rd consistent occurrence.
        assert list(session.scalars(select(Candidate).where(Candidate.status == 'pending'))) == []
        products = list(session.scalars(select(Product).order_by(Product.id)))
        assert all('moshchnost_grilya' in p.attrs for p in products)


def test_reviews_endpoint_includes_product_name_and_category(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from backend.app import auth, files, ingest, main
    from backend.app.db import Base, Document, Offer, Product, Review, Supplier, make_engine

    db = make_engine('sqlite:///' + str(tmp_path / 'rev.db'))
    Base.metadata.create_all(db)
    monkeypatch.setattr(main, 'SessionLocal', sessionmaker(db, expire_on_commit=False))
    monkeypatch.setattr(files, 'DATA', tmp_path)
    monkeypatch.setattr(ingest, 'DATA', tmp_path)
    monkeypatch.setattr(main, 'DATA', tmp_path)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    auth.set_password('TemporaryTestPassword')
    with sessionmaker(db)() as session:
        sup = ingest.add(session, Supplier, name='ООО «Тест»', identity='2222222222')
        cat = ingest.category(session, 'Кофеварки')
        ingest.define(session, cat, 'power_w', 'Мощность', 'number', 'Вт')
        doc = ingest.add(session, Document, filename='k.pdf', path='/k.pdf', file_hash='k', supplier_id=sup.id, status='partial',
                         text='[Страница 1]\nКофеварка X\n\n[Страница 2]\nКофеварка Y')
        prod = ingest.add(session, Product, category_id=cat.id, name='Кофеварка Kitfort KT-722', attrs={'power_w': 850}, schema_version=1)
        offer = ingest.add(session, Offer, document_id=doc.id, product_id=prod.id, line=1, price=None,
                           currency=None, evidence='Кофеварка X', page=1, status='review',
                           raw={'review_fields': ['currency']})
        ingest.add(session, Review, document_id=doc.id, offer_id=offer.id, reason='Неизвестная валюта')
        confirmed = ingest.add(session, Product, category_id=cat.id, name='Кофеварка Y', attrs={})
        ingest.add(session, Offer, document_id=doc.id, product_id=confirmed.id, line=2, price=3500,
                   currency='RUB', evidence='Кофеварка Y', page=2, status='valid')
        session.commit()
    with TestClient(main.app) as client:
        client.post('/api/login', json={'username': 'admin', 'password': 'TemporaryTestPassword'})
        row = client.get('/api/reviews').json()[0]
        assert row['name'] == 'Кофеварка Kitfort KT-722'
        assert row['category'] == 'Кофеварки'
        assert row['review_fields'] == ['currency']
        assert row['scanned_text'] == '[Страница 1]\nКофеварка X\n\n[Страница 2]\nКофеварка Y'
        combined = row['recognized_text']
        assert combined.index('Кофеварка X') < combined.index('Товар: Кофеварка Kitfort KT-722') < combined.index('[Страница 2]')
        assert 'Мощность, Вт: 850' in combined and 'Валюта: требуется сверка' in combined
        assert 'Цена за единицу: 3500 RUB' in combined



def test_model_number_with_three_decimals_and_dollar_glyph_does_not_force_usd():
    from sqlalchemy.orm import Session
    from sqlalchemy import select
    from backend.app import ingest
    from backend.app.db import Base, Document, Offer, Supplier, make_engine

    class FakeReader:
        def __init__(self):
            self.anchors = []

        def fragment(self, number, anchors, raw_line=False, **kwargs):
            self.anchors.append(list(anchors))
            return ['34 900.00 Рх 1 = 34 900.00 Р'], 'Y3JvcA=='

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    reader = FakeReader()
    with Session(engine) as session:
        sup = ingest.add(session, Supplier, name='ИП Васильев Д.С.', identity='123456789012')
        doc = ingest.add(
            session, Document, filename='83385.pdf', path='/83385.pdf', file_hash='83385',
            supplier_id=sup.id,
            text='34 900.00 Рх 1 = 34 900.00 Р\n42 500.00 Рх 2 = 85 000.00 Р',
        )
        ingest.record_item(session, doc, 1, {
            'name': 'Кофемашина DeLonghi Magnifica $ ECAM 22.110',
            'category': 'Кофемашины',
            'price': '34900',
            'currency': None,
            'evidence': 'Кофемашина DeLonghi Magnifica $ ECAM 22.110\n34 900.00 Рх 1 = 34 900.00 Р',
            'page': 1,
            'attributes': {},
        }, unit_reader=reader)
        offer = session.scalar(select(Offer))
        assert reader.anchors == [['34 900.00 Рх 1 = 34 900.00 Р']]
        assert offer.currency == 'RUB'
        assert offer.status == 'valid'


def test_availability_supports_in_stock_out_of_stock_and_on_order():
    from sqlalchemy.orm import Session
    from backend.app import ingest
    from backend.app.catalog import offers_stmt, serialize
    from backend.app.db import Base, Document, Supplier, make_engine

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        sup = ingest.add(session, Supplier, name='ООО «Тест»', identity='3333333333')
        doc = ingest.add(session, Document, filename='av.pdf', path='/av.pdf', file_hash='av', supplier_id=sup.id, text='ok')
        for idx, (avail, days) in enumerate([('in_stock', None), ('on_order', 14), ('out_of_stock', None)], 1):
            ingest.record_item(session, doc, idx, {
                'name': f'Товар {idx}', 'category': 'Чайники', 'price': '1000', 'currency': 'RUB',
                'availability': avail, 'delivery_days': days, 'evidence': 'ok', 'attributes': {},
            })
        rows = [serialize(r) for r in session.execute(offers_stmt().order_by(ingest.Offer.line))]
        assert [(r['availability'], r['availability_status'], r['delivery_days']) for r in rows] == [
            (True, 'in_stock', None),
            (False, 'on_order', 14),
            (False, 'out_of_stock', None),
        ]


def test_crop_stays_within_item_bounds_and_skips_previous_product_price():
    from PIL import Image
    from backend.app.unit_ocr import _locate_name_y, _row_context

    image = Image.new('RGB', (1200, 1000), 'white')
    prev_price = [{'left': '50', 'top': '220', 'width': '200', 'height': '20', 'text': '34 900.00'}]
    name_line = [{'left': '50', 'top': '260', 'width': '350', 'height': '22', 'text': 'Кофеварка Kitfort KT-722'}]
    specs_line = [{'left': '50', 'top': '295', 'width': '500', 'height': '20', 'text': 'мощность 950 Вт'}]
    own_price = [{'left': '50', 'top': '330', 'width': '200', 'height': '20', 'text': '3 120.00'}]
    lines = [prev_price, name_line, specs_line, own_price]
    name_y = _locate_name_y(lines, 'Кофеварка Kitfort KT-722')
    assert name_y == 260
    ctx = _row_context(image, lines, own_price, include_above=True, include_below=False, min_y=name_y - 6)
    texts = [w['text'] for w in ctx]
    assert '34 900.00' not in texts
    assert 'Кофеварка Kitfort KT-722' in texts
    assert '3 120.00' in texts


def test_locate_name_y_handles_table_row_with_prices():
    from backend.app.unit_ocr import _locate_name_y
    lines = [
        [{'left': '50', 'top': '200', 'width': '400', 'height': '20', 'text': 'мощность 1080 Вт, индукционный нагрев'}],
        [{'left': '50', 'top': '400', 'width': '600', 'height': '20', 'text': 'Мультиварка Midea MR-CM50SD 3 825.00 20% 765.00 4 590.00'}],
        [{'left': '50', 'top': '450', 'width': '500', 'height': '20', 'text': 'покрытие, отложенный старт 24ч'}],
    ]
    assert _locate_name_y(lines, 'Мультиварка Midea MR-CM50SD') == 400


def test_ocr_artifact_detection_and_vision_repair(tmp_path, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from backend.app import ingest
    from backend.app.db import Base, Document, Offer, Product, Supplier, make_engine
    from backend.app.structured_extraction import has_ocr_artifact

    assert not has_ocr_artifact('Кофемашина DeLonghi Magnifica S ECAM 22.110')
    assert has_ocr_artifact('Кофемашина DeLonghi Magnifica $ ECAM 22.110')
    assert has_ocr_artifact('Кофемашина ЕСАM')  # Cyrillic ЕСА + Latin M
    assert has_ocr_artifact('3D-Harpes', attribute=True)
    assert not has_ocr_artifact('Bluetooth', attribute=True)

    calls = []
    def respond(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert any(part.get('type') == 'image_url' for part in payload['messages'][1]['content'])
        return httpx.Response(200, json={
            'id': 'vision-1',
            'usage': {'cost_rub': 0.006670256, 'prompt_tokens': 320, 'completion_tokens': 25},
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
                'corrected_name': 'Кофемашина DeLonghi Magnifica S ECAM 22.110',
                'corrected_model': 'ECAM 22.110',
                'currency': 'RUB',
                'supplier': None,
                'attributes': [{'name': '3D-нагрев', 'value': 'да', 'unit': None}],
            }, ensure_ascii=False)}}],
        })

    client = LLMClient(tmp_path / 'ledger.sqlite', {'POLZA_API_KEY': 'fake'}, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(ingest, '_vision_client', lambda: client)

    class FakeReader:
        def item_crop(self, page, name, price=None):
            return b'fake-png'

        def fragment(self, *args, **kwargs):
            return [], None

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        sup = ingest.add(session, Supplier, name='ИП Васильев Д.С.', identity='123456789012')
        doc = ingest.add(
            session, Document, filename='scan.pdf', path='/scan.pdf', file_hash='s1',
            supplier_id=sup.id, details={'ocr': True}, text='Кофемашина DeLonghi Magnifica S ECAM 22.110',
        )
        ingest.record_item(session, doc, 1, {
            'name': 'Кофемашина DeLonghi Magnifica $ ECAM 22.110',
            'category': 'Кофемашины',
            'price': '34900',
            'currency': None,
            'evidence': 'Кофемашина DeLonghi Magnifica $ ECAM 22.110\n34 900.00',
            'page': 1,
            'attributes': {'3D-Harpes': 'да'},
        }, unit_reader=FakeReader())
        prod = session.scalar(select(Product))
        offer = session.scalar(select(Offer))
        assert len(calls) == 1
        assert prod.name == 'Кофемашина DeLonghi Magnifica S ECAM 22.110'
        assert prod.model == 'ECAM 22.110'
        assert offer.currency == 'RUB'
        assert offer.status == 'valid'
        assert prod.attrs.get('attr_3d_nagrev') is True


def test_source_excerpt_expands_price_only_quote_to_include_item_block():
    from types import SimpleNamespace
    from backend.app.structured_extraction import has_alnum_model, source_excerpt

    page = (
        '[Страница 1]\n'
        '## Поз. 1\n'
        'Наименование: Чайник электрический Braun WK 7210\n'
        'Характеристики: мощность 3000 Вт, объём 1.7 n, защита от перегрева\n'
        'Цена с НДС: 4 150.00 руб. | Кол-во: 5 | Сумма: 20 750.00 руб.'
    )
    item = SimpleNamespace(
        page=1,
        name='Чайник электрический Braun WK 7210',
        evidence='Цена с НДС: 4 150.00 руб. | Кол-во: 5 | Сумма: 20 750.00 руб.',
    )
    expanded = source_excerpt(page, item)
    assert 'Чайник электрический Braun WK 7210' in expanded
    assert 'объём 1.7 n' in expanded
    assert '4 150.00 руб.' in expanded
    assert has_alnum_model('Микроволновая печь Bosch FFLO2Z0MSO', 'FFLO2Z0MSO')

def test_phone_measurements_are_separated_before_validation():
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from backend.app import ingest
    from backend.app.db import Base, Document, Product, Review, Supplier, make_engine

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    original = {
        'Экран': '6.78" AMOLED',
        'Оперативная память': '12 ГБ RAM',
        'Встроенная память': '256 ГБ ROM',
    }
    with Session(engine) as session:
        category = ingest.category(session, 'Смартфоны', 'active')
        ingest.define(session, category, 'ekran', 'Экран', 'number', 'дюйм')
        ingest.define(session, category, 'tip_ekrana', 'Тип экрана', 'string')
        ingest.define(session, category, 'ram_gb', 'Оперативная память', 'integer', 'ГБ')
        ingest.define(session, category, 'storage_gb', 'Встроенная память', 'integer', 'ГБ')
        supplier = ingest.add(session, Supplier, name='АО Тест', identity='тест')
        doc = ingest.add(session, Document, filename='phone.pdf', path='/phone.pdf', file_hash='phone',
                         supplier_id=supplier.id, details={'ocr': False})
        item = {'name': 'Realme GT 6', 'category': 'Смартфоны', 'price': '45990', 'currency': 'RUB',
                'evidence': 'Realme GT 6 экран 6.78" AMOLED 12 ГБ RAM 256 ГБ ROM',
                'attributes': original.copy(), 'llm_extraction': {'attributes': [
                    {'name': 'Экран', 'value': '6.78" AMOLED', 'unit': None},
                    {'name': 'Оперативная память', 'value': '12', 'unit': 'ГБ RAM'},
                    {'name': 'Встроенная память', 'value': '256', 'unit': 'ГБ ROM'},
                ]}}
        ingest.record_item(session, doc, 1, item)
        assert session.scalar(select(Product)).attrs == {
            'ekran': 6.78, 'tip_ekrana': 'AMOLED', 'ram_gb': 12, 'storage_gb': 256,
        }
        assert session.scalar(select(Review)) is None
        assert item['llm_extraction']['attributes'][0]['value'] == original['Экран']


def test_phone_normalization_preserves_conflicting_or_ambiguous_values():
    from backend.app.normalization import normalize_phone_attributes

    original = {'Экран': '6.78" AMOLED', 'Тип экрана': 'IPS',
                'Оперативная память': '12 ГБ ROM', 'Встроенная память': '256 ГБ ROM + карта памяти'}
    assert normalize_phone_attributes(original, 'Экран', 'Тип экрана') == original


def test_declared_category_recovers_from_any_active_registry_label():
    from sqlalchemy.orm import Session
    from backend.app.ingest import category, recover_declared_category
    from backend.app.db import Base, make_engine

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        category(session, 'Тепловизоры', 'active')
        category(session, 'Кабели', 'active')
        heading = 'Коммерческое предложение на поставку тепловизоров.'
        items = [{'category': None}, {'category': 'Тепловизоры'}]
        assert recover_declared_category(session, heading, items) is not None
        assert [item['category'] for item in items] == ['Тепловизоры', 'Тепловизоры']
        mixed = [{'category': None}, {'category': 'Кабели'}]
        assert recover_declared_category(session, heading, mixed) is None
        assert recover_declared_category(session, heading + '\nКатегория: Кабели', mixed[:1]) is None
        assert recover_declared_category(session, 'Категория: Неизвестная группа', mixed[:1]) is None
        assert mixed[0]['category'] is None


def test_text_measurement_conversion_checks_every_value_and_dimension():
    from sqlalchemy.orm import Session
    from backend.app import ingest
    from backend.app.db import Base, Product, make_engine
    from backend.app.normalization import infer, typed
    from scripts.normalize_measurements import normalize_measurements

    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        category = ingest.category(session, 'Тестовые товары', 'active')
        ingest.define(session, category, 'charge', 'Ёмкость', 'string')
        ingest.define(session, category, 'power', 'Мощность', 'string')
        mixed = ingest.define(session, category, 'mixed', 'Смешанное поле', 'string')
        first = ingest.add(session, Product, category_id=category.id, name='Один',
                           attrs={'charge': '5 500 мА·ч', 'power': '1,8 кВт', 'mixed': '12 ГБ'})
        second = ingest.add(session, Product, category_id=category.id, name='Два',
                            attrs={'charge': '5400 mAh', 'power': '800 Вт', 'mixed': 'по запросу'})
        plan, skipped = normalize_measurements(session)
        assert plan == [('Ёмкость', 'мАч', 2), ('Мощность', 'Вт', 2)]
        assert skipped == ['Смешанное поле'] and first.attrs['charge'] == '5 500 мА·ч'
        normalize_measurements(session, apply=True)
        assert first.attrs == {'charge': 5500, 'power': 1800, 'mixed': '12 ГБ'}
        assert second.attrs == {'charge': 5400, 'power': 800, 'mixed': 'по запросу'}
        assert mixed.dtype == 'string'
        assert normalize_measurements(session)[0] == []
    assert infer('5500 мА·ч') == ('number', 'мАч')
    assert typed('24 мес.', 'number', 'мес') == 24
    assert typed('1,5 кВт', 'number', 'Вт') == 1500

def test_explicit_pack_size_preserves_unit_price_and_disables_bad_price_suggestions():
    from sqlalchemy.orm import Session
    from sqlalchemy import select
    from backend.app import ingest
    from backend.app.db import Base, Document, Offer, Review, Supplier, make_engine
    from backend.app.normalization import convert_pack_quantity, suggested_unit_price

    source = 'Стоимость: 92 900.00 руб./ед. (без НДС) количество 1 упак. (уп. = 4 шт) итого 371 600.00 руб.'
    assert convert_pack_quantity(source, '2', 'упак.', '92900', '371600') is None
    assert convert_pack_quantity(source, '1', 'упак.', '92900', '371500') is None
    assert convert_pack_quantity(source.replace(' (уп. = 4 шт)', ''), '1', 'упак.', '92900', '371600') is None
    assert suggested_unit_price('187000', '6', 'ед.') is None
    engine = make_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        supplier = ingest.add(session, Supplier, name='АО Тест', identity='тест')
        doc = ingest.add(session, Document, filename='pack.pdf', path='/pack.pdf', file_hash='pack',
                         supplier_id=supplier.id, text=source)
        ingest.record_item(session, doc, 1, dict(category='Тест', name='Упаковка', currency='RUB', unit='упак.',
                           price='92900', quantity='1', line_total='371600', evidence=source, attributes={}))
        offer = session.scalar(select(Offer))
        assert offer.status == 'valid' and offer.unit == 'шт' and offer.price == Decimal('92900')
        assert offer.raw['quantity'] == '4' and offer.raw['package_quantity'] == '1'
        assert offer.raw['units_per_package'] == '4' and offer.evidence == source
        assert session.scalar(select(Review)) is None
