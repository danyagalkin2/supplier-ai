"""One manual comparison against cached Flash Lite results under a shared $0.05 cap."""
import argparse
import hashlib
import json
from decimal import Decimal
from backend.app.llm import LLMClient, MODEL, ROOT, nano
from backend.app.parsing import parse_pdf
from scripts.llm_pilot import CASES, read_excerpt, verified_prices

QWEN = 'qwen/qwen3.5-397b-a17b'
TABLES = {
    'KP-0038': {'E8 Piano Black': 113980, 'KT-7124': 9632, 'ECAM 22.110.B': 31358},
    'KP-0012': {'Xelsis SM7685': 94075, 'ECAM 250.31.SB': 43396, 'EP2224/40': 31477},
}


class ComparisonClient(LLMClient):
    def _generation_options(self, model):
        return {"reasoning": {"enabled": False}} if model == QWEN else {}

    def _route(self, model):
        if model == QWEN:
            return 'deepinfra/fp8', Decimal('.45'), Decimal('3')
        return super()._route(model)

    def _ceiling(self, payload, input_rate, output_rate):
        # Byte-level tokenizers cannot emit more text tokens than UTF-8 bytes.
        # Include the serialized schema and a generous allowance for chat template tokens.
        size = len(json.dumps(payload, ensure_ascii=False).encode()) + 4096
        if size > 16384:
            raise ValueError('Sample exceeds the experiment input bound')
        return nano((size * input_rate + payload['max_tokens'] * output_rate) / 1_000_000)


def samples():
    for case in CASES:
        yield case[0], *read_excerpt(case), case[3]
    for name, reference in TABLES.items():
        path = ROOT/'data/raw'/(name+'.pdf')
        raw = parse_pdf(path, ROOT/'data/processed')['text']
        text = raw[raw.index('Категория:'):raw.index('Условия:')].strip()
        yield name, hashlib.sha256(path.read_bytes()).hexdigest(), text, reference


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', action='store_true')
    if not parser.parse_args().run:
        parser.exit(message='Use --run to authorize the bounded comparison.\n')
    client = ComparisonClient()
    client.cap = min(client.cap, Decimal('.05'))
    client.retries = 0
    rows = []
    path = ROOT/'evaluation/reports/qwen-comparison.json'
    for name, doc_hash, text, reference in samples():
        for model in (MODEL, QWEN):
            client.config['LLM_EXTRACTION_MODEL'] = model
            result = client.extract(doc_hash, text)
            correct = verified_prices(result['items'], reference)
            row = dict(document=name, model=model, correct=correct, expected=len(reference),
                       returned=len(result['items']), usage=client.last_usage, items=result['items'])
            rows.append(row)
            path.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
            print(name,model,correct,len(reference),client.last_usage,flush=True)
    print(client.status())


if __name__ == '__main__':
    main()
