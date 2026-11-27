"""Import locally generated smartphone quotations and verify the published offers."""
from decimal import Decimal
import os
import time
import httpx
from demo.scripts.generate_benchmark_phones import DEST, ROOT, offers

FIELDS = {'Аккумулятор': ('battery_mah', 'integer', 'мАч'),
          'Камера': ('camera_mp', 'number', 'МП'),
          'Встроенная память': ('storage_gb', 'integer', 'ГБ'),
          'Гарантия': ('warranty_months', 'integer', 'мес'),
          'Экран': ('display_type', 'string', None)}


def main():
    password = os.getenv('ADMIN_PASSWORD') or (ROOT/'data/runtime/first-login.txt').read_text().strip()
    with httpx.Client(base_url='http://127.0.0.1:8765', timeout=60, trust_env=False) as c:
        def get(path, **params):
            return c.get('/api/'+path, params=params).raise_for_status().json()
        def post(path, **kwargs):
            return c.post('/api/'+path, **kwargs).raise_for_status().json()
        post('login', json={'username':'admin','password':password})
        archive=DEST/'Смартфоны-для-загрузки.zip'
        with archive.open('rb') as f:
            result=post('documents', files={'file':(archive.name, f, 'application/zip')})
        ids={d['id'] for d in result['documents']}
        for _ in range(60):
            docs=[d for d in get('documents') if d['id'] in ids]
            if all(d['status']=='done' for d in docs) and len(docs)==len(offers()):
                break
            time.sleep(1)
        else:
            raise RuntimeError([(d['filename'],d['status'],d['error']) for d in docs])
        for label,(key,dtype,unit) in FIELDS.items():
            candidates=[a for a in get('schema')['candidates'] if a['category']=='Смартфоны' and a['name']==label]
            if any(a['document_id'] not in ids for a in candidates):
                raise RuntimeError('Обнаружен кандидат из постороннего документа')
            if candidates:
                post('candidates/'+str(candidates[0]['id']),json=dict(action='approve',key=key,dtype=dtype,unit=unit))
        cat=next(v for v in get('schema')['categories'] if v['name']=='Смартфоны')
        if cat['status']=='pending':
            post('categories/'+str(cat['id']),json={'action':'approve'})
        rows=[r for r in get('catalog',category='Смартфоны') if r['document_id'] in ids]
        expected={(ref,name,Decimal(price)) for ref,group in offers().items() for name,price in group}
        actual={(r['filename'].split('_ДЕМО')[0],r['name'],Decimal(r['price_rub'])) for r in rows}
        assert actual==expected and len(rows)==len(expected)
        for r in rows:
            fields=offers()[r['filename'].split('_ДЕМО')[0]][(r['name'],r['price_rub'])]
            for label,raw in fields.items():
                key,dtype,unit=FIELDS[label]
                assert r['attributes'][key]==(int(raw.split()[0]) if unit else raw)
        q='Смартфоны, встроенная память от 512 ГБ'
        found=get('search',q=q)
        assert not found['warnings'] and len(found['results'])==5
        print(f'{len(ids)} PDF · {len(rows)} предложений · {len({r["name"] for r in rows})} моделей')
        print(q,[(r['name'],r['price_rub']) for r in found['results']])

if __name__=='__main__':
    main()
