"""Start an empty local catalog for a witnessed, cold PDF import."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def initialize(parent):
    parent.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix='session-', dir=parent)).resolve()
    os.environ['SUPPLIER_DATA_DIR'] = str(path)
    os.environ['SUPPLIER_DATABASE_URL'] = 'sqlite:///' + str(path / 'catalog.sqlite3')
    (path / 'runtime').mkdir()
    current = ROOT / 'data/runtime/admin.hash'
    if current.is_file():
        shutil.copy2(current, path / 'runtime/admin.hash')
    else:
        subprocess.run([sys.executable, '-m', 'scripts.admin', '--init'], cwd=ROOT, check=True)
    from alembic import command
    from alembic.config import Config
    command.upgrade(Config(str(ROOT / 'alembic.ini')), 'head')
    return path


if __name__ == '__main__':
    path = initialize(ROOT / 'data/manual')
    print(f'Пустая база и отдельный кэш: {path}', flush=True)
    print('Вход admin с текущим паролем. При первом создании пароля см. runtime/first-login.txt в каталоге сессии.', flush=True)
    os.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'backend.app.main:app',
                             '--host', '127.0.0.1', '--port', '8766'])
