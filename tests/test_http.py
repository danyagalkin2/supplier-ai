import io
from pathlib import Path
from zipfile import ZipFile
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from backend.app import auth, files, ingest, main
from backend.app.db import Base, make_engine


def test_authenticated_upload_review_retry_export(tmp_path, monkeypatch):
    db = make_engine('sqlite:///' + str(tmp_path / 'test.db'))
    Base.metadata.create_all(db)
    monkeypatch.setattr(main, 'SessionLocal', sessionmaker(db, expire_on_commit=False))
    monkeypatch.setattr(files, 'DATA', tmp_path)
    monkeypatch.setattr(ingest, 'DATA', tmp_path)
    monkeypatch.setattr(main, 'DATA', tmp_path)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    # This broad legacy UI regression uses the offline demo parser as a fixture;
    # the Gemini-backed upload path is exercised separately below.
    from backend.app import structured_extraction, parsing
    def demo_response(path, *, on_text=None):
        parsed = parsing.parse_pdf(path, cache_dir=tmp_path / 'processed')
        if on_text:
            on_text(parsed['text'])
        return parsed
    monkeypatch.setattr(structured_extraction, 'parse_quotation', demo_response)
    def demo_batch(factory, ids, paid=False):
        for doc_id in ids:
            with factory() as s:
                ingest.process(s, doc_id, paid=paid)
    monkeypatch.setattr(main, 'process_batch', demo_batch)
    auth.set_password('TemporaryTestPassword')
    filename = 'A-multiple.pdf'
    contents = (Path('demo/synthetic_documents') / filename).read_bytes()
    with TestClient(main.app) as c:
        assert c.get('/api/catalog').status_code == 401
        assert c.post('/api/login', json={'username': 'admin', 'password': 'TemporaryTestPassword'}).status_code == 200
        buf = io.BytesIO()
        with ZipFile(buf, 'w') as z:
            z.writestr(filename, contents)
        result = c.post('/api/documents', files={'file': ('offers.zip', buf.getvalue())}).json()
        assert result['queued'] == 1
        doc = result['documents'][0]['id']
        assert c.get(f'/api/documents/{doc}/pdf').content == contents
        items = c.get(f'/api/documents/{doc}/items').json()
        assert len(items) == 2
        # Russian labels must be populated even when starting from an empty DB (not field_***).
        assert items[0]['attribute_labels']['power_w'] == 'Мощность, Вт'
        assert items[0]['attribute_labels']['kettle_l'] == 'Объём чайника, л'
        assert c.post('/api/documents', files={'file': (filename, contents)}).json()['duplicates'] == 1
        assert c.post(f'/api/documents/{doc}/retry').status_code == 200
        assert len(c.get(f'/api/documents/{doc}/items').json()) == 2

        # New category and VOCAB attributes are auto-accepted, with category notification in schema inbox.
        schema = c.get('/api/schema').json()
        cat = schema['categories'][0]
        assert cat['status'] == 'active'
        assert not any(n['kind'] == 'category_added' and n['category_id'] == cat['id'] for n in schema['notifications'])
        assert c.post(f'/api/categories/{cat["id"]}', json={'action': 'rename', 'name': 'Электрочайники'}).status_code == 200
        assert c.get('/api/schema').json()['notifications'] == []
        assert len(c.get('/api/search', params={'q': 'Электрочайники'}).json()['results']) == 2
        assert len(c.get('/api/search', params={'q': 'Электрочайники', 'actual_only': True}).json()['results']) == 2
        assert '2480.50' in c.get('/api/search/export', params={'q': 'Электрочайники'}).text
        # Document-level review (e.g. F-missing-price) exposes scanned_text and supplier suggestions, and allows manual approval.
        f_pdf = (Path('demo/synthetic_documents') / 'F-missing-price.pdf').read_bytes()
        c.post('/api/documents', files={'file': ('F-missing-price.pdf', f_pdf)})
        revs = c.get('/api/reviews').json()
        assert len(revs) == 1
        assert 'Veya K-Plus' in revs[0]['scanned_text']
        assert 'ООО «Учебная мануфактура Вея»' in revs[0]['suppliers']
        assert c.post(f'/api/reviews/{revs[0]["id"]}', json={
            'action': 'approve', 'name': 'Чайник Veya K-Plus', 'supplier': revs[0]['suppliers'][0],
            'price': '3100', 'currency': 'RUB'
        }).status_code == 200

        # Quality screen starts empty and blocks evaluation until smartphones are uploaded.
        q_empty = c.get('/api/quality').json()
        assert q_empty['report'] is None and q_empty['has_smartphones'] is False
        assert c.post('/api/quality').status_code == 422

        # Uploading smartphone corpus works without spamming duplicate camera proposals, then quality check succeeds.
        phones_zip = Path('demo/benchmark_phones/Смартфоны-для-загрузки.zip').read_bytes()
        c.post('/api/documents', files={'file': ('phones.zip', phones_zip)})
        schema_after = c.get('/api/schema').json()
        assert schema_after['candidates'] == []
        q_report = c.post('/api/quality')
        assert q_report.status_code == 200
        assert q_report.json()['comparison'][-1]['points'] == 25
        assert c.get('/api/quality').json()['comparison'][-1]['points'] == 25
        assert 'Supplier AI' in c.get('/api/quality/export?format=csv').text
        assert c.post('/api/logout').status_code == 200
        assert c.get(f'/api/documents/{doc}/pdf').status_code == 401


def test_supplier_lookup_reuses_name_with_inn(tmp_path):
    from backend.app.db import Supplier
    db = make_engine('sqlite:///' + str(tmp_path / 'suppliers.db'))
    Base.metadata.create_all(db)
    with sessionmaker(db)() as session:
        supplier = Supplier(identity='1234567890', inn='1234567890', name='ООО «Сервис-партнёр»')
        session.add(supplier)
        session.flush()
        assert ingest.find_supplier(session, 'ООО «Сервис-партнёр»') is supplier
        assert ingest.find_supplier(session, 'ООО «Сервис-партнёр»', '0987654321') is None


def test_upload_uses_complete_model_response_and_preserves_input_on_api_failure(tmp_path, monkeypatch):
    from backend.app import structured_extraction as extraction
    from backend.app.llm import LLMError
    db = make_engine('sqlite:///' + str(tmp_path / 'llm.db'))
    Base.metadata.create_all(db)
    monkeypatch.setattr(main, 'SessionLocal', sessionmaker(db, expire_on_commit=False))
    monkeypatch.setattr(files, 'DATA', tmp_path)
    monkeypatch.setattr(ingest, 'DATA', tmp_path)
    monkeypatch.setattr(main, 'DATA', tmp_path)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    auth.set_password('TemporaryTestPassword')
    source = '[Страница 1]\nАО Авто\nАвтомобиль Тест 123 RUB'
    monkeypatch.setattr(extraction, 'read_document', lambda path: (source, False))
    response = {'document_type':'offer', 'supplier':'АО Авто', 'supplier_inn':None, 'document_date':'2026-01-01', 'valid_until':None,
        'items':[{'name':'Автомобиль Тест', 'category':'Автомобили', 'brand':None, 'model':None,
                  'quantity':None, 'unit':None, 'line_total': None, 'unit_price':'123', 'currency':'RUB', 'exchange_rate':None,
                  'availability':None, 'delivery_days':None,
                  'attributes':[{'name':'Цвет', 'value':'красный', 'unit':None}], 'page':1,
                  'evidence':'Автомобиль Тест 123 RUB'}]}
    received = []
    def fake_extract(client, text, *, run_id):
        received.append(text)
        return extraction.Quotation.model_validate(response)
    monkeypatch.setattr(extraction, 'extract_document', fake_extract)
    contents = Path('demo/synthetic_documents/A-multiple.pdf').read_bytes()
    with TestClient(main.app) as c:
        c.post('/api/login', json={'username':'admin', 'password':'TemporaryTestPassword'})
        result = c.post('/api/documents', files={'file':('auto.pdf', contents)}).json()
        doc = result['documents'][0]['id']
        assert received == [source]
        items = c.get(f'/api/documents/{doc}/items').json()
        assert items[0]['name'] == 'Автомобиль Тест'
        assert items[0]['category'] == 'Автомобили'
        assert items[0]['price_rub'] == '123.00'
        assert items[0]['status'] == 'valid'
        assert not any(n['kind'] == 'category_added' for n in c.get('/api/schema').json()['notifications'])
        def fail(*args, **kwargs):
            raise LLMError('Проверочная ошибка API')
        monkeypatch.setattr(extraction, 'extract_document', fail)
        c.post(f'/api/documents/{doc}/retry')
        row = next(d for d in c.get('/api/documents').json() if d['id'] == doc)
        assert row['status'] == 'error' and 'Проверочная ошибка API' in row['error']
        assert c.get(f'/api/documents/{doc}/pdf').content == contents
        assert c.get(f'/api/documents/{doc}/items').json()[0]['name'] == 'Автомобиль Тест'


def test_upload_accepts_multiple_pdfs_as_one_batch(tmp_path, monkeypatch):
    db = make_engine('sqlite:///' + str(tmp_path / 'multi.db'))
    Base.metadata.create_all(db)
    monkeypatch.setattr(main, 'SessionLocal', sessionmaker(db, expire_on_commit=False))
    monkeypatch.setattr(files, 'DATA', tmp_path)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    auth.set_password('TemporaryTestPassword')
    batches = []
    monkeypatch.setattr(main, 'work', batches.append)
    pdfs = Path('demo/synthetic_documents')
    first = (pdfs / 'A-multiple.pdf').read_bytes()
    second = (pdfs / 'B-attribute.pdf').read_bytes()
    with TestClient(main.app) as client:
        client.post('/api/login', json={'username': 'admin', 'password': 'TemporaryTestPassword'})
        response = client.post('/api/documents', files=[
            ('file', ('первый.pdf', first, 'application/pdf')),
            ('file', ('второй.pdf', second, 'application/pdf')),
            ('file', ('повтор.pdf', first, 'application/pdf')),
        ])
        assert response.status_code == 200
        batch = response.json()
        assert batch['queued'] == 2 and batch['duplicates'] == 1
        assert [d['filename'] for d in batch['documents']] == ['первый.pdf', 'второй.pdf', 'повтор.pdf']
        ids = [d['id'] for d in batch['documents']]
        assert ids[2] == ids[0] and batches == [ids[:2]]


def test_paid_search_keeps_product_family_before_sorting(tmp_path, monkeypatch):
    from backend.app import paid
    from backend.app.db import Document, Offer, Product

    db = make_engine('sqlite:///' + str(tmp_path / 'paid-search.db'))
    Base.metadata.create_all(db)
    factory = sessionmaker(db, expire_on_commit=False)
    monkeypatch.setattr(main, 'SessionLocal', factory)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    auth.set_password('TemporaryTestPassword')
    with factory() as s:
        cat = ingest.category(s, 'Смартфоны', 'active')
        ingest.define(s, cat, 'storage_gb', 'Встроенная память', 'integer', 'ГБ')
        ingest.define(s, cat, 'display_type', 'Тип экрана', 'string')
        doc = ingest.add(s, Document, filename='demo.pdf', path='/demo.pdf', file_hash='fixture', status='done')
        for n, (name, storage) in enumerate([('Other One', 256)] * 5 + [
            ('Acme Nova 15', 128), ('Acme Nova 16', 256)], 1):
            product = ingest.add(s, Product, name=name, category_id=cat.id, attrs={'storage_gb': storage, 'display_type': 'OLED' if 'Nova' in name else 'IPS'})
            ingest.add(s, Offer, document_id=doc.id, product_id=product.id, line=n, price_rub=n, status='valid')
        s.commit()
    plan = dict(category='Смартфоны', product_term=None, unresolved=[],
                filters=[dict(key='storage_gb', operator='gt', value='128')])
    monkeypatch.setattr(paid, 'understand', lambda s, query: plan)
    with TestClient(main.app) as client:
        client.post('/api/login', json={'username': 'admin', 'password': 'TemporaryTestPassword'})
        result = client.post('/api/search/understand', params={'q': 'Nova с памятью больше 128 ГБ'}).json()
        assert [row['name'] for row in result['results']] == ['Acme Nova 16']
        assert result['filters'][0]['label'] == 'Встроенная память'
        assert result['filters'][-1]['value'] == 'nova'
        plan['product_term'] = 'Nova 99'
        result = client.post('/api/search/understand', params={'q': 'Nova 99 с памятью больше 128 ГБ'}).json()
        assert result['results'] == []

        plan.update(product_term='телефонов', filters=[dict(key='display_type', operator='eq', value='OLED')])
        query = 'Мне нужны топ-5 телефонов с OLED экраном.'
        local = client.get('/api/search', params={'q': query}).json()
        paid_result = client.post('/api/search/understand', params={'q': query}).json()
        for result in (local, paid_result):
            assert [row['name'] for row in result['results']] == ['Acme Nova 15', 'Acme Nova 16']
            assert [f['attribute'] for f in result['filters']] == ['display_type']


def test_paid_search_accepts_price_as_builtin_filter(tmp_path, monkeypatch):
    from backend.app import paid
    from backend.app.db import Document, Offer, Product

    db = make_engine('sqlite:///' + str(tmp_path / 'paid-price.db'))
    Base.metadata.create_all(db)
    factory = sessionmaker(db, expire_on_commit=False)
    monkeypatch.setattr(main, 'SessionLocal', factory)
    monkeypatch.setattr(auth, 'PASSWORD_FILE', tmp_path / 'pw')
    auth.set_password('TemporaryTestPassword')
    with factory() as s:
        cat = ingest.category(s, 'Тостеры и сэндвич-мейкеры', 'active')
        ingest.define(s, cat, 'power_w', 'Мощность', 'number', 'Вт')
        doc = ingest.add(s, Document, filename='demo.pdf', path='/demo.pdf', file_hash='fixture', status='done')
        for n, (power, price) in enumerate([(800, 2000), (850, 3500), (950, 4000)], 1):
            product = ingest.add(s, Product, name=f'Тостер {n}', category_id=cat.id, attrs={'power_w': power})
            ingest.add(s, Offer, document_id=doc.id, product_id=product.id, line=n, price_rub=price, status='valid')
        s.commit()

    def structured(*args):
        return dict(category='Тостеры и сэндвич-мейкеры', product_term=None, unresolved=[],
                    filters=[dict(key='power_w', operator='gte', value='850'),
                             dict(key='price', operator='lte', value='3500')])

    from types import SimpleNamespace
    monkeypatch.setattr(paid, 'LLMClient', lambda: SimpleNamespace(structured=structured))
    with TestClient(main.app) as client:
        client.post('/api/login', json={'username': 'admin', 'password': 'TemporaryTestPassword'})
        result = client.post('/api/search/understand', params={
            'q': 'Тостеры и сэндвич-мейкеры, мощность от 850 Вт, цена до 3500 рублей',
        }).json()
        assert [row['name'] for row in result['results']] == ['Тостер 2']
        assert result['filters'][-1]['attribute'] == 'price_rub'
