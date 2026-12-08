import hashlib
import os
import tempfile
from pathlib import Path
from zipfile import BadZipFile
from docling_parse.pdf_errors import PdfLoadError
from docling_parse.pdf_parser import DoclingPdfParser
from .db import DATA
from scripts.prepare_data import repair_windows_filename
from .upload_formats import DOCUMENT_TYPES, archive_documents, render_document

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
    filename = repair_windows_filename(filename)
    suffix=Path(filename).suffix.lower()
    if suffix not in DOCUMENT_TYPES | {'.zip', '.rar'} or not 0<len(body)<=MAX_BYTES:
        raise ValueError('Поддерживаются PDF, DOCX, EML, ZIP и RAR до 32 МБ')
    dest=DATA/'uploads'
    dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        work = Path(tmp)
        archive = suffix not in DOCUMENT_TYPES
        source = work / ('source' + suffix)
        if archive:
            source.write_bytes(body)
        files = archive_documents(source) if archive else [(filename, body)]
        entries = []
        seen = set()
        try:
            for name, raw in files:
                if name in seen:
                    raise ValueError(f'В архиве повторяется имя файла «{name}»')
                seen.add(name)
                ext = Path(name).suffix.lower()
                digest = hashlib.sha256(raw).hexdigest()
                item_dir = work / str(len(entries))
                item_dir.mkdir()
                preview = item_dir / (digest + '.pdf')
                render_document(ext, raw, preview)
                check_pdf(preview)
                if ext != '.pdf':
                    preview.with_suffix(ext).write_bytes(raw)
                entries.append((name, preview))
        except (BadZipFile, RuntimeError, OSError, UnicodeError, NotImplementedError) as exc:
            raise ValueError('Не удалось прочитать документ или архив. Проверьте формат и пароль.') from exc
        if not entries:
            raise ValueError('В архиве нет документов PDF, DOCX или EML')

        result = []
        for name, preview in entries:
            for path in preview.parent.iterdir():
                saved = dest / path.name
                if not saved.exists():
                    os.replace(path, saved)
            result.append((name, dest / preview.name))
        if archive:
            saved = dest / (hashlib.sha256(body).hexdigest() + suffix)
            if not saved.exists():
                os.replace(source, saved)
        return result
