"""Compare independent full-document Gemini extractions; no catalog writes."""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys
import uuid

from backend.app.llm import LLMClient, LLMError, MODEL
from backend.app.structured_extraction import extract_document, read_document

DEFAULT_DOCS = [Path('demo/synthetic_documents/A-multiple.pdf'), Path('demo/synthetic_documents/E-currency.pdf')]


def key(value):
    return ' '.join((value or '').casefold().replace('ё', 'е').split())


def item_signature(item):
    try:
        price = str(Decimal(item.unit_price).normalize()) if item.unit_price is not None else None
    except InvalidOperation:
        price = item.unit_price
    return (key(item.name), key(item.model), price, key(item.currency))


def repeat_comparison(results):
    signatures = [Counter(item_signature(i) for i in r.items) for r in results]
    pairs = [(a, b) for n, a in enumerate(signatures) for b in signatures[n + 1:]]
    return {'successful_runs': len(results), 'identical_item_runs': len({json.dumps(sorted(s.items(), key=str), ensure_ascii=False) for s in signatures}) == 1 if signatures else None,
            'pairwise_item_agreement': (round(sum(2 * sum((a & b).values()) / (sum(a.values()) + sum(b.values())) if a or b else 1 for a, b in pairs) / len(pairs), 4) if pairs else None)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', nargs='*', type=Path, help='PDF files (default: two synthetic demo documents)')
    parser.add_argument('--runs', type=int, default=5, help='independent calls per document (default: 5)')
    parser.add_argument('--run', action='store_true', help='send paid requests; otherwise only extract local text')
    parser.add_argument('--output', type=Path, help='save JSON report at this path')
    parser.add_argument('--reference', type=Path, help='JSON эталон: имя PDF → список {name, unit_price}')
    args = parser.parse_args()
    if not 1 <= args.runs <= 20:
        parser.error('--runs must be between 1 and 20')
    paths = args.pdf or DEFAULT_DOCS
    if any(not p.is_file() or p.suffix.lower() != '.pdf' for p in paths):
        parser.error('all documents must be existing PDF files')
    reference = json.loads(args.reference.read_text(encoding="utf-8")) if args.reference else {}
    client = LLMClient()
    batch = uuid.uuid4().hex
    before = client.status()
    report = {'model': MODEL, 'paid': args.run, 'runs_per_document': args.runs, 'budget_before': before, 'documents': []}
    failed = False
    try:
        for path in paths:
            text, ocr = read_document(path)
            row = {'file': str(path), 'ocr': ocr, 'characters': len(text), 'runs': []}
            report['documents'].append(row)
            print(f'\n{path}: {len(text)} символов, OCR: {ocr}', file=sys.stderr, flush=True)
            results = []
            if args.run:
                for n in range(args.runs):
                    try:
                        result = extract_document(client, text, run_id=f'{batch}:{len(report["documents"])}:{n}')
                        results.append(result)
                        row['runs'].append({'run': n + 1, 'usage': client.last_usage, 'extraction': result.model_dump()})
                        print(f'  Повтор {n+1}: позиций {len(result.items)}, стоимость ${client.last_usage["cost"]}', file=sys.stderr, flush=True)
                    except LLMError as exc:
                        row['runs'].append({'run': n + 1, 'error': str(exc)})
                        failed = True
                        print(f'  Ошибка: {exc}', file=sys.stderr, flush=True)
                        break
                row['comparison'] = repeat_comparison(results)
                if path.name in reference:
                    expected = Counter((key(i['name']), str(Decimal(str(i['unit_price'])).normalize()) if i.get('unit_price') is not None else None) for i in reference[path.name])
                    for entry, result in zip((r for r in row['runs'] if 'extraction' in r), results):
                        actual = Counter((item_signature(i)[0], item_signature(i)[2]) for i in result.items)
                        correct = sum((expected & actual).values())
                        entry['accuracy'] = {'correct_name_and_price': correct, 'expected_items': sum(expected.values()), 'extracted_items': sum(actual.values()),
                                             'recall': correct / sum(expected.values()) if expected else None,
                                             'precision': correct / sum(actual.values()) if actual else None}
                costs = [Decimal(r['usage']['cost']) for r in row['runs'] if r.get('usage')]
                if costs:
                    row['mean_cost_per_run_usd'] = str(sum(costs) / len(costs))
                    row['estimated_300_similar_documents_usd'] = str(sum(costs) / len(costs) * 300)
            if failed:
                break
    finally:
        after = client.status()
        report['budget_after'] = after
        report['actual_cost_usd'] = str(Decimal(after['spent_usd']) - Decimal(before['spent_usd']))
        report['note'] = 'Совпадение повторов не является оценкой точности: для неё нужен независимый эталон.'
        output = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output + '\n', encoding='utf-8')
        print(output)
    if failed:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
