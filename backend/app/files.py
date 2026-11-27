import hashlib
import os
import tempfile
from pathlib import Path
from zipfile import BadZipFile
import pymupdf
from .db import DATA
from scripts.prepare_data import extract_archive

MAX_BYTES=32*1024*1024


def check_pdf(path):
    try:
        with pymupdf.open(path) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or not 1<=pdf.page_count<=10:
                raise ValueError('Ожидается PDF без пароля, до 10 страниц')
            for page in pdf:
                if max(page.rect.width,page.rect.height)>5000:
                    raise ValueError('Слишком большая страница PDF')
    except RuntimeError as exc:
        raise ValueError('Не удалось открыть PDF') from exc


def store_upload(filename, body):
    filename=Path(filename.replace('\\','/')).name
    suffix=Path(filename).suffix.lower()
    if suffix not in ('.pdf','.zip') or not 0<len(body)<=MAX_BYTES:
        raise ValueError('Поддерживаются PDF и ZIP до 32 МБ')
    dest=DATA/'uploads'
    dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        path=Path(tmp)/('source'+suffix)
        path.write_bytes(body)
        if suffix=='.pdf':
            files=[(filename,path)]
        else:
            try:
                names=extract_archive(path,Path(tmp)/'files')
            except (BadZipFile,RuntimeError,OSError,NotImplementedError) as exc:
                raise ValueError('Архив повреждён или защищён паролем') from exc
            files=[(n,Path(tmp)/'files'/n) for n in names]
        if not files:
            raise ValueError('В архиве нет PDF')
        for _,p in files:
            check_pdf(p)
        result=[]
        for name,p in files:
            with p.open('rb') as f:
                digest=hashlib.file_digest(f,'sha256').hexdigest()
            saved=dest/(digest+'.pdf')
            if not saved.exists():
                os.replace(p,saved)
            result.append((name,saved))
        return result
