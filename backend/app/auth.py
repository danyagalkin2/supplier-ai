import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from fastapi import HTTPException, Request
from .db import DATA

PASSWORD_FILE=DATA/'runtime/admin.hash'
_lock=threading.Lock()
_sessions={}
_failures={}


def set_password(password):
    if len(password)<10:
        raise ValueError('Минимум 10 символов')
    salt=secrets.token_bytes(16)
    key=hashlib.scrypt(password.encode(),salt=salt,n=2**15,r=8,p=1,maxmem=67108864)
    tmp=PASSWORD_FILE.with_suffix('.'+secrets.token_hex(4))
    with os.fdopen(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as out:
        out.write(salt.hex()+':'+key.hex())
    tmp.replace(PASSWORD_FILE)
    with _lock:
        _sessions.clear()


def login(request, username, password):
    host=request.client.host if request.client else 'localhost'
    now=time.monotonic()
    with _lock:
        _failures[host]=[t for t in _failures.get(host,[]) if t>now-60]
        if len(_failures[host])>=8:
            raise HTTPException(429,'Повторите вход через минуту')
        _failures[host].append(now)
    if not PASSWORD_FILE.exists():
        raise HTTPException(503,'Задайте пароль командой python -m scripts.admin')
    salt,key=PASSWORD_FILE.read_text().split(':')
    check=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=2**15,r=8,p=1,maxmem=67108864)
    if not hmac.compare_digest(key,check.hex()) or username!='admin':
        raise HTTPException(401,'Проверьте имя пользователя и пароль')
    token=secrets.token_urlsafe(32)
    with _lock:
        for old in [k for k,t in _sessions.items() if t<now]:
            del _sessions[old]
        _sessions[token]=now+43200
        _failures.pop(host,None)
    return token


def authenticated(request:Request):
    token=request.cookies.get('supplier_session','')
    if _sessions.get(token,0)<time.monotonic():
        raise HTTPException(401,'Войдите в рабочее пространство')


def logout(request):
    with _lock:
        _sessions.pop(request.cookies.get('supplier_session',''),None)
