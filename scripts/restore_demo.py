"""Build a new demo database and atomically select it for the next local launch."""
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from dotenv import dotenv_values

def restore():
    root=Path(__file__).resolve().parents[1]
    if os.getenv('SUPPLIER_DATABASE_URL') or dotenv_values(root/'.env').get('SUPPLIER_DATABASE_URL'):
        raise SystemExit('Для локального переключателя снимите явный SUPPLIER_DATABASE_URL.')
    run=root/'data/runtime'
    run.mkdir(parents=True,exist_ok=True)
    path=run/f'demo-{uuid4().hex}.sqlite3'
    url='sqlite:///'+path.as_posix()
    subprocess.run([sys.executable,'-m','scripts.bootstrap','demo'],cwd=root,
                   env={**os.environ,'SUPPLIER_DATABASE_URL':url},check=True)
    cfg=run/'database.url'
    tmp=run/f'{path.stem}.url'
    tmp.write_text(url+'\n')
    tmp.replace(cfg)
    print('Новая демонстрационная база готова. Перезапустите сервер.')

if __name__=='__main__':
    restore()
