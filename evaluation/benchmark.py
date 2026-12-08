"""Offline evaluation. Production search never imports labels or historical answers."""
from contextlib import contextmanager
import csv
import hashlib
import io
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
EVALUATION = ROOT / "evaluation"

CORPUS_NOTE = (
    "Все 16 КП в benchmark — синтетические учебные реконструкции строк эталона Excel. "
    "Модели и цены совпадают с эталоном, а характеристики для фильтров заданы для теста. "
    "Это проверка регрессии поиска, а не независимое сравнение с исходными документами поставщиков."
)

DEFAULT_PHONE_ARCHIVE = ROOT / "demo/benchmark_phones/Смартфоны-для-загрузки.zip"


def benchmark_archive():
    configured = os.getenv("SUPPLIER_BENCHMARK_ARCHIVE")
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else ROOT / path
    if DEFAULT_PHONE_ARCHIVE.is_file():
        return DEFAULT_PHONE_ARCHIVE
    archives = sorted((ROOT / "input_data").glob("*.zip"))
    if len(archives) != 1:
        raise ValueError("Укажите SUPPLIER_BENCHMARK_ARCHIVE или оставьте один ZIP в input_data.")
    return archives[0]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_name(value):
    value = unicodedata.normalize("NFKC", value or "").casefold()
    # The reference workbook uses both 'Apple iPhone' and 'iPhone'.
    return " ".join(re.sub(r"^apple\s+(?=iphone\b)", "", value.strip()).split())


def document_id(value):
    match = re.match(r"^(?:кп|kp)[\s_-]*(\d+)(?:$|[_.\s-])", Path(value or "").name, re.I)
    return match[1] if match else None


def matches(actual, expected, *, compare_price=True):
    if not actual or document_id(actual.get("document") or actual.get("filename")) != document_id(expected["document"]):
        return False
    names = {normalized_name(actual.get(key)) for key in ("name", "model")}
    if normalized_name(expected["name"]) not in names:
        return False
    if not compare_price:
        return True
    try:
        return Decimal(str(actual.get("price_rub"))) == Decimal(expected["price_rub"])
    except (ValueError, InvalidOperation):
        return False


def score(expected, results):
    """One point per expected rank. A missing prediction always earns zero."""
    actual = results[:len(expected)]
    positions = []
    allowed = []
    for rank, options in enumerate(expected):
        item = actual[rank] if rank < len(actual) else None
        accepted = any(matches(item, opt) for opt in options)
        identity = any(matches(item, opt, compare_price=False) for opt in options)
        if accepted:
            reason = "Совпадает"
        elif item is None:
            reason = "Нет результата"
        elif identity:
            reason = "Расходится цена в рублях"
        else:
            reason = "Другая позиция или документ"
        positions.append({"rank": rank + 1, "expected": options, "actual": item,
                          "match": accepted, "reason": reason})
        allowed.append([j for j, row in enumerate(actual) if any(matches(row, opt) for opt in options)])
    # Match distinct offers to distinct reference slots, including accepted alternatives.
    assigned = {}

    def assign(slot, seen):
        for j in allowed[slot]:
            if j in seen:
                continue
            seen.add(j)
            if j not in assigned or assign(assigned[j], seen):
                assigned[j] = slot
                return True
        return False

    set_points = sum(assign(i, set()) for i in range(len(expected)))
    return {"points": sum(p["match"] for p in positions), "set_points": set_points, "positions": positions}


def historical(cases, teams):
    comparisons = []
    for team in teams:
        points = sum(row["points"] for row in team["observations"])
        exact = overlap = 0
        for case, obs in zip(cases, team["observations"], strict=True):
            if case["id"] != obs["case"]:
                raise ValueError("Ошибка идентификатора запроса baseline")
            result = score(case["expected"], [position[0] for position in obs["answers"]])
            exact += result["points"]
            overlap += result["set_points"]
        maximum = sum(len(q["expected"]) for q in cases)
        comparisons.append({
            "name": team["name"], "points": points, "maximum": maximum, "ratio": points / maximum,
            "seconds": team["seconds_cached"], "source": team["source"], "summary_text": team["summary_text"],
            "summary_source": team["summary_source"], "exact_points": exact, "set_points": overlap,
            "metric": "Ручные баллы Excel", "points_cached": team["points_cached"],
            "observations": team["observations"],
        })
    return comparisons


def ranked_reference(positions):
    """Preserve price direction and apply the filename order within equal prices."""
    ranked = []
    for _, group in groupby(positions, key=lambda options: tuple(sorted({Decimal(o["price_rub"]) for o in options}))):
        ranked.extend(sorted(group, key=lambda options: min(o["document"] for o in options)))
    return ranked


def evaluate(search_fn, *, corpus, preparation=None, catalog_reference=False):
    fixture = read_json(EVALUATION / "datasets/queries.json")
    correction = read_json(EVALUATION / "datasets/catalog-correction.json") if catalog_reference else None
    cases = []
    for case in fixture["queries"]:
        positions = case["expected"]
        change = correction["queries"].get(case["id"]) if correction else None
        if change:
            removed = [change["remove"]]
            if removed not in positions:
                raise ValueError("Строка для корректировки отсутствует в эталоне Excel")
            positions = [slot for slot in positions if slot != removed] + [[change["append"]]]
        if correction:
            positions = [[min(slot, key=lambda offer: offer["document"])] for slot in positions]
        cases.append({**case, "expected": ranked_reference(positions)})
    teams = read_json(EVALUATION / "baselines/historical.json")["teams"]
    rows = []
    for case in cases:
        start = perf_counter()
        response = search_fn(case["query"])
        seconds = perf_counter() - start
        results = [{key: row.get(key) for key in ("name", "model", "price_rub", "filename", "supplier")}
                   for row in response["results"][:5]]
        scored = score(case["expected"], results)
        rows.append({"id": case["id"], "source": case["source"], "query": case["query"],
                     "seconds": seconds, "returned": len(results), "warnings": response.get("warnings", []),
                     "historical": {t["name"]: t["observations"][len(rows)]["points"] for t in teams}, **scored})
    maximum = sum(len(q["positions"]) for q in rows)
    points = sum(q["points"] for q in rows)
    comparison = historical(cases, teams)
    comparison.append({
        "name": "Supplier AI", "points": points, "exact_points": points, "maximum": maximum,
        "ratio": points / maximum, "set_points": sum(q["set_points"] for q in rows),
        "seconds": sum(q["seconds"] for q in rows) / len(rows),
        "metric": "Exact Top-5 Position Match",
        "source": "Сверенный эталон по исходным КП" if correction else "Локальный поиск на полном доступном архиве",
        "summary_text": None, "summary_source": None,
    })
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "note": correction["note"] if correction else CORPUS_NOTE,
            "reference_note": correction["note"] if correction else None,
            "source": fixture["source"], "corpus": corpus, "preparation": preparation,
            "comparison": comparison, "queries": rows}


def expected_corpus():
    archive = benchmark_archive()
    if not archive.is_file():
        raise ValueError(f"Архив benchmark не найден: {archive}")
    with ZipFile(archive) as zf:
        hashes = {hashlib.sha256(zf.read(entry)).hexdigest() for entry in zf.infolist()
                  if entry.filename.lower().endswith(".pdf") and "__MACOSX" not in entry.filename.split("/")}
    if not hashes:
        raise ValueError("В архиве нет коммерческих предложений.")
    return archive, hashes


def report_csv(report):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["solution", "query_id", "query", "metric", "points", "max_points", "seconds", "source"])
    for i, case in enumerate(report["queries"]):
        for team in report["comparison"]:
            obs = team.get("observations")
            row = obs[i] if obs is not None else case
            writer.writerow([team["name"], case["id"], case["query"], team["metric"], row["points"],
                             len(case["positions"]), row["seconds"], team["source"]])
    return buf.getvalue()


def report_md(report):
    lines = ["# Отчёт по поиску ТОП-5", "", report["note"], "",
             f"Время прогона (UTC) {report['generated_at']}. "
             f"В архиве и базе по {report['corpus']['documents']} уникальных PDF.", "",
             "| Решение | Баллы | Точность | Exact по позициям | Совпадение состава | Секунд на запрос |",
             "|---|---:|---:|---:|---:|---:|"]
    for t in report["comparison"]:
        lines.append(f"| {t['name']} | {t['points']}/{t['maximum']} | {t['ratio']:.0%} | "
                     f"{t['exact_points']} | {t['set_points']} | {t['seconds']:.6f} |")
    lines += ["", "Исторические баллы перенесены из листа «Метрика». Exact и совпадение состава "
                  "пересчитаны для всех четырёх решений. В сводке «Метрики (5 показателей)» у Школы 21 "
                  "указано 14/25, сумма баллов по запросам даёт 12/25.", ""]
    prep = report["preparation"]
    lines.append(f"Наполнение базы с доступным кэшем разбора заняло {prep['seconds']:.3f} с. Время первоначального OCR отдельно не измерялось." if prep and prep.get("seconds") is not None
                 else "Отдельный замер первичного наполнения каталога отсутствует.")
    for case in report["queries"]:
        lines += ["", f"## {case['id']}. {case['query']}", "",
                  f"Совпадений по позициям {case['points']}/5, по составу {case['set_points']}/5. "
                  f"Результатов {case['returned']}. Время {case['seconds']:.6f} с.", ""]
        for p in case["positions"]:
            expected = " / ".join(f"{e['document']} {e['name']} ({e['price_rub']} ₽)" for e in p["expected"])
            row = p["actual"]
            actual = f"{row['filename']} {row['name']} ({row['price_rub']} ₽)" if row else "—"
            lines.append(f"{p['rank']}. {expected} → {actual}. {p['reason']}.")
        if case["warnings"]:
            lines.extend(["", " ".join(case["warnings"])])
    return "\n".join(lines) + "\n"


def save_report(report, directory):
    directory.mkdir(exist_ok=True, parents=True)
    reports = {"csv": report_csv(report), "md": report_md(report),
               "json": json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"}
    # Each reader sees a complete file. POSIX rename keeps concurrent HTTP downloads safe.
    for ext, content in reports.items():
        with NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", delete=False, newline="") as tmp:
            tmp.write(content)
        os.replace(tmp.name, directory / f"latest.{ext}")


@contextmanager
def _file_lock(lock_path):
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def run_benchmark():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from backend.app.catalog import search
    from backend.app.db import Dataset, Document

    directory = EVALUATION / "reports"
    directory.mkdir(exist_ok=True, parents=True)
    with _file_lock(directory / ".run.lock"):
        archive, hashes = expected_corpus()
        default_db = ROOT / "data/benchmark_phones.sqlite3"
        benchmark_url = os.getenv("SUPPLIER_BENCHMARK_DATABASE_URL")
        if not benchmark_url and not default_db.exists():
            raise ValueError("Сначала запустите python -m scripts.bootstrap benchmark")
        engine = create_engine(benchmark_url or f"sqlite:///{default_db.as_posix()}")
        try:
            with Session(engine) as session:
                state = session.get(Dataset, 1)
                if not state or state.name != "benchmark":
                    raise ValueError("Требуется отдельный каталог benchmark.")
                documents = session.query(Document.file_hash, Document.text, Document.details).all()
                actual = {d.file_hash for d in documents}
                if hashes != actual:
                    raise ValueError(f"Состав корпуса отличается от ZIP. Нет в базе {len(hashes - actual)}, "
                                     f"лишних {len(actual - hashes)}. Подготовьте отдельную benchmark-базу.")
                ocr = sum(bool((d.details or {}).get("ocr")) for d in documents)
                corpus = {"file": archive.name, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                          "documents": len(actual), "verified_file_hashes": True, "ocr": ocr,
                          "with_text": sum(bool((d.text or "").strip()) for d in documents),
                          "offers": session.scalar(text("SELECT COUNT(*) FROM offers")),
                          "categories": list(session.scalars(text("SELECT name FROM categories ORDER BY name")))}
                report = evaluate(lambda q: search(session, q, limit=5), corpus=corpus,
                                  preparation={"seconds": float(state.seconds)} if state.seconds is not None else None)
            save_report(report, directory)
            return report
        finally:
            engine.dispose()


if __name__ == "__main__":
    report = run_benchmark()
    print(report_md(report))
