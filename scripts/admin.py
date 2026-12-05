import argparse
import getpass
import os
import secrets
from backend.app.auth import PASSWORD_FILE,set_password
from backend.app.db import DATA


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--init',action='store_true',help='Создать пароль только при первом запуске')
    args=p.parse_args()
    if args.init:
        if not PASSWORD_FILE.exists():
            password=os.environ.get('ADMIN_PASSWORD') or secrets.token_urlsafe(15)
            set_password(password)
            if not os.environ.get('ADMIN_PASSWORD'):
                first_login = DATA / 'runtime/first-login.txt'
                with os.fdopen(os.open(first_login, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
                    f.write(password + '\n')
                print(f'Пароль для admin сохранён в {first_login}')
    else:
        password=os.getenv('ADMIN_PASSWORD') or getpass.getpass('Новый пароль admin: ')
        set_password(password)
        (DATA/'runtime/first-login.txt').unlink(missing_ok=True)
        print('Пароль сохранён. Перезапустите сервер для отзыва активных сессий.')
