"""Prepare immutable-source work copies, deterministic holdout and parse cache."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import unicodedata
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.parsing import atomic_write, parse_pdf

# Four distinct categories and three layouts. Exclusion happens before seeding.
HOLDOUT_PREFIXES = ("КП_16764_", "КП_31417_", "КП_31992_", "KP-0012.")


def repair_windows_filename(name):
    if any('─' <= ch <= '▟' for ch in name):
        try:
            restored = name.encode('cp866').decode('utf-8')
        except UnicodeError:
            return name
        if any('а' <= ch.casefold() <= 'я' or ch.casefold() == 'ё' for ch in restored):
            return restored
    return name


def extract_archive(archive, dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    result = {}
    with ZipFile(archive) as zf:
        entries = zf.infolist()
        if len(entries) > 500 or sum(i.file_size for i in entries) > 256 * 1024**2:
            raise ValueError("Архив превышает лимит распаковки")
        for entry in entries:
            path = PurePosixPath(entry.filename.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError("Недопустимый путь в ZIP")
            if entry.is_dir() or "__MACOSX" in path.parts or path.name.startswith(".") or path.suffix.lower() != ".pdf":
                continue
            name = path.name
            if not entry.flag_bits & 2048:
                try:
                    name = name.encode("cp437").decode("utf8")
                except UnicodeError:
                    name = repair_windows_filename(name)
            name = unicodedata.normalize("NFC", name)
            if entry.file_size > 16 * 1024**2 or name in result:
                raise ValueError("Недопустимый размер или повтор имени PDF")
            content = zf.read(entry)
            if not content.startswith(b"%PDF-"):
                raise ValueError("Отсутствует заголовок PDF")
            out = dest / name
            if out.is_symlink() or out.exists() and out.read_bytes() != content:
                raise ValueError(f"Конфликт имени файла {name}")
            if not out.exists():
                with out.open("xb") as stream:
                    stream.write(content)
            result[name] = hashlib.sha256(content).hexdigest()
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--skip-parser", action="store_true")
    options = cli.parse_args()
    raw = ROOT / "data/raw"
    archives = sorted((ROOT / "input_data").glob("*.zip"))
    if len(archives) != 1:
        raise SystemExit("Ожидается один ZIP в input_data")
    hashes = extract_archive(archives[0], raw)
    names = sorted(hashes)
    hold = [name for name in names if name.startswith(HOLDOUT_PREFIXES)]
    hold_dir = ROOT / "demo/heldout_documents"
    hold_dir.mkdir(parents=True, exist_ok=True)
    for name in hold:
        target = hold_dir / name
        if not target.exists():
            shutil.copyfile(raw/name, target)
    manifest = dict(bootstrap=[n for n in names if n not in hold], heldout=hold, benchmark=names, sha256=hashes)
    atomic_write(ROOT / "demo/manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    if not options.skip_parser:
        for name in names:
            parse_pdf(raw/name, ROOT/"data/processed")
    print(f"PDF {len(names)}, начальный каталог {len(names)-len(hold)}, отложено {len(hold)}")


if __name__ == "__main__":
    main()
