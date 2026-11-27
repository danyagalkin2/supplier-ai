"""Paired follow-up on one quotation with an explicit price serialization example."""
import argparse
import json
from decimal import Decimal
from backend.app.llm import EXTRACTION, MODEL, ROOT, TABLE_PROMPT
from scripts.compare_models import ComparisonClient, QWEN, samples
from scripts.llm_pilot import verified_prices


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--document', choices=['19961', 'KP-0038'], default='19961')
    args = parser.parse_args()
    if not args.run:
        parser.exit(message='Pass --run to make a capped request.\n')
    client = ComparisonClient()
    client.cap = min(client.cap, Decimal('.05'))
    client.retries = 0
    name, doc_hash, text, reference = next(s for s in samples() if s[0] == args.document)
    instruction = TABLE_PROMPT + (
        ' Поле price имеет тип string или null. Когда цена единицы указана, запиши её цифрами '
        'в строке без разделителя тысяч и символа валюты. Например, для '
        '«1 234,50 ₽ × 2 = 2 469,00 ₽» запиши "price":"1234.50", "currency":"RUB". '
        'Если источник не позволяет установить цену единицы, запиши null.')
    rows = []
    for model in (MODEL, QWEN):
        client.config['LLM_EXTRACTION_MODEL'] = model
        result = client.structured('extraction', doc_hash, text, '1', 'price-example-v1', instruction, EXTRACTION)
        rows.append(dict(document=name, model=model, correct=verified_prices(result['items'], reference),
                         expected=len(reference), items=result['items'], usage=client.last_usage))
        (ROOT/'evaluation/reports'/('qwen-price-example.json' if name == '19961' else 'qwen-price-example-hard.json')).write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        print(model, rows[-1]['correct'], client.last_usage, flush=True)
    print(client.status())


if __name__ == '__main__':
    main()
