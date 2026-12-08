import io
import os
import shutil
import stat
import unicodedata
from email import policy
from email.parser import BytesParser
from html import escape
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import pymupdf
import rarfile
from bs4 import BeautifulSoup
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError

from scripts.prepare_data import repair_windows_filename

DOCUMENT_TYPES = {".pdf", ".docx", ".eml"}
ARCHIVE_LIMIT = 256 * 1024**2
MEMBER_LIMIT = 16 * 1024**2
MAX_PAGES = 10

if os.name == "nt":
    winrar = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WinRAR" / "UnRAR.exe"
    if not shutil.which("unrar") and winrar.is_file():
        rarfile.UNRAR_TOOL = str(winrar)
    if not shutil.which("bsdtar") and (tar := shutil.which("tar")):
        rarfile.BSDTAR_TOOL = tar


def _archive_member(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or (path.parts and ":" in path.parts[0]):
        raise ValueError("Недопустимый путь в архиве")
    if "__MACOSX" in path.parts or path.suffix.lower() not in DOCUMENT_TYPES:
        return None
    return repair_windows_filename(path.name)


def archive_documents(path):
    is_zip = path.suffix == ".zip"
    try:
        with (ZipFile(path) if is_zip else rarfile.RarFile(path, errors="strict")) as archive:
            if not is_zip and archive.needs_password():
                raise ValueError("Архив защищён паролем")
            entries = archive.infolist()
            if len(entries) > 500 or sum(entry.file_size for entry in entries) > ARCHIVE_LIMIT:
                raise ValueError("Архив превышает лимит распаковки")
            for entry in entries:
                name = _archive_member(entry.filename)
                is_link = stat.S_ISLNK(entry.external_attr >> 16) if is_zip else not (entry.is_file() or entry.is_dir())
                if is_link:
                    raise ValueError("Ссылки внутри архивов не поддерживаются")
                if name and not entry.is_dir():
                    if entry.file_size > MEMBER_LIMIT:
                        raise ValueError("Документ внутри архива превышает 16 МБ")
                    if is_zip and not entry.flag_bits & 2048:
                        try:
                            name = name.encode("cp437").decode("utf-8")
                        except UnicodeError:
                            pass
                    with archive.open(entry) as stream:
                        raw = stream.read(MEMBER_LIMIT + 1)
                    if len(raw) != entry.file_size:
                        raise ValueError("Размер документа не соответствует заголовку архива")
                    yield unicodedata.normalize("NFC", name), raw
    except rarfile.RarCannotExec as exc:
        raise ValueError("Для сжатого RAR нужен UnRAR или совместимый распаковщик") from exc
    except rarfile.Error as exc:
        raise ValueError("Не удалось прочитать RAR. Проверьте архив и пароль.") from exc


def _write_html(html, path):
    page = pymupdf.paper_rect("a4")
    area = page + (40, 40, -40, -40)
    story = pymupdf.Story(html, user_css="body {font-family: sans-serif} td {padding: 4px; border: 1px solid black}")
    stream = io.BytesIO()
    writer = pymupdf.DocumentWriter(stream)
    try:
        for _ in range(MAX_PAGES):
            more, _ = story.place(area)
            story.draw(writer.begin_page(page))
            writer.end_page()
            if not more:
                break
        else:
            raise ValueError("После преобразования документ занимает больше 10 страниц")
    finally:
        writer.close()
    path.write_bytes(stream.getvalue())


def _docx_html(raw):
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(entry.file_size for entry in entries) > ARCHIVE_LIMIT:
                raise ValueError("DOCX превышает лимит распаковки")
        document = Document(io.BytesIO(raw))
    except (PackageNotFoundError, XMLSyntaxError, KeyError) as exc:
        raise ValueError("Ожидается корректный документ DOCX") from exc

    fragments = []
    for element in document.iter_inner_content():
        if isinstance(element, Paragraph):
            fragments.append("<p>" + escape(element.text).replace("\n", "<br>") + "</p>")
        elif isinstance(element, Table):
            rows = ["<tr>" + "".join("<td>" + escape(cell.text) + "</td>" for cell in row.cells) + "</tr>"
                    for row in element.rows]
            fragments.append("<table>" + "".join(rows) + "</table>")
    return "".join(fragments)


def _email_pdf(raw, path):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    fields = [str(message.get(field, "")) for field in ("Subject", "From", "Date")]
    if not any(fields) and not message.get("MIME-Version"):
        raise ValueError("Ожидается корректное письмо EML")
    body = message.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        text = body.get_content(errors="replace")
        if body.get_content_subtype() == "html":
            soup = BeautifulSoup(text, "html.parser")
            for tag in soup(["script", "style", "head"]):
                tag.decompose()
            text = soup.get_text("\n", strip=True)
    attachments = [part for part in message.iter_attachments()
                   if PurePosixPath(part.get_filename() or "").suffix.lower() in (".pdf", ".docx")]
    if not (text.strip() or attachments):
        raise ValueError("В письме нет текста или вложений PDF/DOCX")
    with pymupdf.open() as combined:
        if text.strip():
            description = "<br>".join(escape(field) for field in fields if field)
            _write_html("<p>" + description + "</p>" + "<p>" + escape(text).replace("\n", "<br>") + "</p>", path)
            with pymupdf.open(path) as rendered:
                combined.insert_pdf(rendered)
        for part in attachments:
            attachment = part.get_payload(decode=True) or b""
            if PurePosixPath(part.get_filename()).suffix.lower() == ".docx":
                _write_html(_docx_html(attachment), path)
                attachment = path.read_bytes()
            with pymupdf.open(stream=attachment, filetype="pdf") as pdf:
                if pdf.needs_pass or len(combined) + len(pdf) > MAX_PAGES:
                    raise ValueError("Ожидаются вложения без пароля и не больше 10 страниц на письмо")
                combined.insert_pdf(pdf)
        path.write_bytes(combined.tobytes())


def render_document(suffix, raw, path):
    if suffix == ".pdf":
        path.write_bytes(raw)
    elif suffix == ".docx":
        _write_html(_docx_html(raw), path)
    else:
        _email_pdf(raw, path)
