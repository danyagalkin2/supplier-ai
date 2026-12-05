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
        assert any(n['kind'] == 'category_added' and n['category_id'] == cat['id'] for n in schema['notifications'])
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
