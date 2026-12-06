"""Seed demo and benchmark independently. No network or paid calls."""
import argparse
import json
import os
import shutil
import time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

PHONE_FIELDS={
    'Аккумулятор':('battery_mah','Ёмкость аккумулятора','integer','мАч',
                   ['аккумулятор','аккумулятором','аккумулятора','ёмкость аккумулятора']),
    'Камера':('camera_mp','Основная камера','integer','МП',
              ['камера','камерой','основная камера']),
    'Встроенная память':('storage_gb','Встроенная память','integer','ГБ',
                         ['встроенная память','встроенной памяти','память']),
    'Гарантия':('warranty_months','Гарантия','integer','мес',
                ['гарантия','гарантией','срок гарантии']),
    'Экран':('display_type','Тип экрана','string',None,
             ['экран','экраном','тип экрана']),
}


def bootstrap(mode, *, reset=False):
    if mode=='benchmark':
        custom_db=os.getenv('SUPPLIER_BENCHMARK_DATABASE_URL')
        data_root=Path(os.environ.get('SUPPLIER_DATA_DIR') or ROOT/'data').resolve()
        if reset:
            if custom_db:
                raise ValueError('--reset is limited to the local benchmark_phones.sqlite3 database')
            db=data_root/'benchmark_phones.sqlite3'
            for suffix in ('','-wal','-shm'):
                path=Path(str(db)+suffix)
                if path.exists():
                    path.unlink()
            shutil.rmtree(data_root/'benchmark_phones_raw',ignore_errors=True)
        os.environ['SUPPLIER_DATABASE_URL']=custom_db or f'sqlite:///{(data_root / "benchmark_phones.sqlite3").as_posix()}'
    from alembic import command
    from alembic.config import Config
    from backend.app.db import DATA, Dataset, SessionLocal
    from backend.app.ingest import VOCAB, category, define, process, register
    from backend.app.normalization import canonical, infer
    from backend.app.parsing import parse_pdf
    manifest=json.loads((ROOT/'demo/manifest.json').read_text())
    if mode=='benchmark':
        from evaluation.benchmark import expected_corpus
        from scripts.prepare_data import extract_archive
        archive,_=expected_corpus()
        source_dir=DATA/'benchmark_phones_raw'
        names=sorted(extract_archive(archive,source_dir))
    else:
        names=manifest['bootstrap']
        source_dir=DATA/'raw'
    t=time.monotonic()
    command.upgrade(Config(str(ROOT/'alembic.ini')),'head')
    with SessionLocal() as s:
        state=s.get(Dataset,1)
        if state and state.name!=mode:
            raise ValueError('Эта база принадлежит другому набору')
        first=state is None
        if first:
            state=Dataset(id=1,name=mode)
            s.add(state)
        # Discover only attributes actually observed in the selected corpus.
        schema={}
        for name in names:
            parsed=parse_pdf(source_dir/name,DATA/'processed')
            for row in parsed['items']:
                if row.get('category'):
                    schema.setdefault(row['category'],{}).update(row['attributes'])
        for name,fields in schema.items():
            cat=category(s,name,'active')
            for k,v in fields.items():
                phone_field=PHONE_FIELDS.get(k) if name=='Смартфоны' else None
                if phone_field:
                    key,label,dtype,unit,aliases=phone_field
                else:
                    dtype,unit=infer(v)
                    key=canonical(k)
                    label,dtype,unit,aliases=VOCAB.get(k,[k,dtype,unit,[]])
                define(s,cat,key,label,dtype,unit,aliases)
        s.commit()
        (DATA/'processed'/f'{mode}-schema.json').write_text(json.dumps({n:list(f) for n,f in schema.items()},ensure_ascii=False,indent=2))
        for name in names:
            doc,new=register(s,source_dir/name,name)
            if new or doc.status in ('queued','processing'):
                s.commit()
                process(s,doc.id,offline_seed=True)
        if first:
            state.seconds=round(time.monotonic()-t,3)
        s.commit()
        if mode=='benchmark':
            (DATA/'benchmark-preparation.json').write_text(json.dumps({'seconds':float(state.seconds)}))
        print(f'{mode}: {len(names)} документов; {time.monotonic()-t:.2f} с')

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['demo','benchmark'])
    parser.add_argument('--reset',action='store_true',help='rebuild only the local phone benchmark database')
    args=parser.parse_args()
    bootstrap(args.mode,reset=args.reset)
