import hashlib
import os
import tempfile
from pathlib import Path
from zipfile import BadZipFile
from docling_parse.pdf_errors import PdfLoadError
from docling_parse.pdf_parser import DoclingPdfParser
from .db import DATA
from scripts.prepare_data import extract_archive

MAX_BYTES=32*1024*1024


def check_pdf(path):
    parser=DoclingPdfParser()
    pdf=None
    try:
        pdf=parser.load(str(path))
        count=pdf.number_of_pages()
        if not 1<=count<=10:
            raise ValueError('Ожидается PDF без пароля, до 10 страниц')
        for _,page in pdf.iterate_pages():
            if max(page.dimension.width,page.dimension.height)>5000:
                raise ValueError('Слишком большая страница PDF')
    except (PdfLoadError,RuntimeError) as exc:
        raise ValueError('Ожидается корректный PDF без пароля') from exc
    finally:
        if pdf is not None and hasattr(pdf,'unload'):
            pdf.unload()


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
