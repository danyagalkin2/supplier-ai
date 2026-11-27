"""Manual, bounded pilot. Dry run by default. Run from the repository root."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path

from backend.app.llm import LLMClient, LLMError, MODEL, ROOT

# These ranges contain only product lines, including the price column.
CASES = (
    ("19961", "Микроволновая печь LG", "17 940.00 ₽",
     {"MS-2042DB": 5240, "KOR-5A0W": 4120, "ME81KRW-1": 6890, "FFL020MS0": 8970}),
    ("19287", "1. Чайник электрический", "итого 10 260.00 руб.",
     {"KO 3711": 2890, "HD9350": 3420}),
    ("80010", "1. Мультиварка Cuckoo", "Сумма: 9 870.00 руб.",
     {"CMC-HE1055F": 14500, "PMC 0517AD": 5280, "RK812140": 9870}),
)
REPORT = ROOT / "data" / "llm" / "pilot.json"


def read_excerpt(case):
    number, begin, end, _ = case
    path, = (ROOT / "data" / "raw").glob("КП_" + number + "_*.pdf")
    text = subprocess.check_output(["pdftotext", "-layout", str(path), "-"], timeout=20).decode()
    start = text.index(begin)
    stop = text.index(end, start) + len(end)
    excerpt = text[start:stop].strip()
    if re.search(r"@|\+7\s*\(|ИНН|Директор", excerpt):
        raise ValueError("Текст содержит контактный реквизит.")
    return hashlib.sha256(path.read_bytes()).hexdigest(), excerpt


def verified_prices(items, expected):
    def compact(value):
        return re.sub(r"[^A-ZА-Я0-9]", "", (value or "").upper())
    seen = set()
    for item in items:
        try:
            price = Decimal(re.sub(r"[^\d.,]", "", item["price"]).replace(",", "."))
        except (TypeError, ArithmeticError):
            continue
        for model, target in expected.items():
            if (compact(model) in compact(item["name"] + " " + (item["model"] or ""))
                    and price == target):
                seen.add(model)
    return len(seen)


def save(payload):
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=REPORT.parent, delete=False, encoding="utf8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(f.name, REPORT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Разрешить оплачиваемый пилот на трёх КП")
    args = parser.parse_args()
    excerpts = [read_excerpt(case) for case in CASES]
    client = LLMClient()
    # The pilot uses a single attempt for each document per run.
    client.retries = 0
    stats = client.status()
    corpus_size = len(list((ROOT / "data" / "raw").glob("*.pdf")))
    report = {"model": MODEL, "planned_documents": 3, "corpus_documents": corpus_size,
              "before": stats, "results": []}
    if not args.run:
        print(json.dumps({**report, "input_bytes": [len(text.encode()) for _, text in excerpts]},
                         ensure_ascii=False, indent=2))
        return
    for case, (doc_hash, text) in zip(CASES, excerpts):
        try:
            result = client.extract(doc_hash, text)
            report["results"].append({"document": case[0], "json_valid": True,
                                      "items": len(result["items"]), "reference_items": len(case[3]),
                                      "usage": client.last_usage, "extracted_items": result["items"],
                                      "correct_model_and_price": verified_prices(result["items"], case[3])})
        except LLMError as exc:
            report["results"].append({"document": case[0], "error": str(exc)})
            break
        finally:
            report["after"] = client.status()
            save(report)
    if len(report["results"]) == 3 and all(row.get("json_valid") for row in report["results"]):
        sample_cost = sum(Decimal(row["usage"]["cost"]) for row in report["results"])
        report["sample_extrapolated_archive_usd"] = str(sample_cost * corpus_size / len(CASES))
    save(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if any("error" in row for row in report["results"]):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
