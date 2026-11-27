"""Extract the workbook's reference answers and historical evidence, without editing it."""
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEAM_COLUMNS = {
    "Giga Cowork": ("B", "C", "B", "C"),
    "Школа 21": ("D", "E", "C", "D"),
    "Claude Cowork": ("F", "G", "D", "E"),
}


def parse_positions(value):
    # A slash on a separate line denotes another accepted answer for this rank.
    positions = []
    for line in value.strip().splitlines():
        line = line.strip()
        if not line or line == "/":
            continue
        match = re.fullmatch(
            r"(?:(\d+)\.\s*)?(КП_\d+)\s+(.+?):\s*(?:[\d .,]+\$\s*/\s*)?"
            r"([\d .,]+)\s*руб\.?", line, re.I
        )
        if not match:
            raise ValueError(f"Нераспознанная строка Excel: {line!r}")
        rank, document, model, price = match.groups()
        if rank:
            if int(rank) != len(positions) + 1:
                raise ValueError(f"Нарушен порядок строк Excel: {line!r}")
            positions.append([])
        if not positions:
            raise ValueError("Пустая позиция эталона")
        price = Decimal(price.replace(" ", "").replace(",", ".")).quantize(Decimal("0.01"))
        positions[-1].append({"document": document, "name": model, "price_rub": str(price)})
    return positions


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def import_workbook(path):
    from openpyxl import load_workbook
    cached = load_workbook(path, data_only=True)
    formulas = load_workbook(path, data_only=False)
    analysis, metric, summary = cached.worksheets
    source = {
        "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sheets": cached.sheetnames,
    }
    cases, teams = [], []
    for i in range(3, 8):
        expected = parse_positions(analysis[f"H{i}"].value)
        if len(expected) != 5:
            raise ValueError("В исходном эталоне ожидаются пять позиций.")
        cases.append({
            "id": f"Q{i - 2}", "query": analysis[f"A{i}"].value,
            "source": f"{analysis.title}!A{i}, H{i}",
            "school_query": analysis[f"I{i}"].value, "expected": expected,
        })
    for team, (answers, notes, col, sc) in TEAM_COLUMNS.items():
        observations = []
        for offset, case in enumerate(cases):
            row = offset + 3
            raw = analysis[f"{answers}{row}"].value
            repeat = analysis[f"{answers}{row + 7}"].value
            observations.append({
                "case": case["id"], "answers_raw": raw, "answers": parse_positions(raw),
                "notes": analysis[f"{notes}{row}"].value.strip(),
                "points": metric[f"{col}{offset + 5}"].value,
                "seconds": metric[f"{col}{offset + 15}"].value,
                "timing_notes": analysis[f"J{row}"].value,
                "repeat_identical": raw == repeat,
                "source": f"{analysis.title}!{answers}{row}; {metric.title}!{col}{offset + 5}",
            })
        teams.append({
            "name": team, "observations": observations,
            "source": f"{metric.title}!{col}5:{col}11, {col}15:{col}20",
            "points_cached": metric[f"{col}10"].value,
            "ratio_cached": metric[f"{col}11"].value,
            "seconds_cached": metric[f"{col}20"].value,
            "summary_text": summary[f"{sc}6"].value,
            "summary_source": f"{summary.title}!{sc}6",
            "accuracy_formula": formulas[metric.title][f"{col}11"].value.strip(),
            "points_formula": formulas[metric.title][f"{col}10"].value.strip(),
            "time_formula": formulas[metric.title][f"{col}20"].value.strip(),
        })
    write_json(ROOT / "evaluation/datasets/queries.json", {"source": source, "queries": cases})
    write_json(ROOT / "evaluation/baselines/historical.json", {"source": source, "teams": teams})


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("path", nargs="?", type=Path)
    args = cli.parse_args()
    import_workbook(args.path or next((ROOT / "input_data").glob("*.xlsx")))
