"""Detect orientation and fine skew angle on scanned PDFs and save before/after previews."""
import argparse
from pathlib import Path
import subprocess

import pymupdf

from backend.app.deskew import (
    deskew_image,
    draw_compare_grid,
    png_bytes,
    render_pdf_page,
    tesseract_bin,
)

DEFAULT_FILES = (
    Path('data/raw/КП_77889_ЭлектроПлюс.pdf'),
    Path('data/raw/КП_83385_Васильев_Д.С..pdf'),
)
OUT_DIR = Path('data/deskew_preview')


def ocr_text(image) -> str:
    proc = subprocess.run(
        [tesseract_bin(), 'stdin', 'stdout', '-l', 'rus+eng', '--psm', '6'],
        input=png_bytes(image),
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode(errors='replace')


def process_pdf(pdf_path: Path, out_dir: Path, dpi: int = 300) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = pdf_path.stem
    out_pdf = pymupdf.open()
    with pymupdf.open(str(pdf_path)) as src:
        page_count = len(src)
        rects = [page.rect for page in src]
    for idx, rect in enumerate(rects, 1):
        before = render_pdf_page(pdf_path, idx, dpi=dpi)
        after, coarse_rot, osd_conf, skew_deg = deskew_image(before)
        suffix = f'_p{idx}' if page_count > 1 else ''
        before_path = out_dir / f'{stem}{suffix}_before.png'
        after_path = out_dir / f'{stem}{suffix}_after.png'
        compare_path = out_dir / f'{stem}{suffix}_compare.png'
        before.save(before_path)
        after.save(after_path)
        draw_compare_grid(before, after, f'rot={coarse_rot} skew={skew_deg:+.2f} deg').save(compare_path)

        w, h = (rect.height, rect.width) if coarse_rot in (90, 270) else (rect.width, rect.height)
        new_page = out_pdf.new_page(width=w, height=h)
        new_page.insert_image(new_page.rect, stream=png_bytes(after))

        raw_txt = ocr_text(before)
        fixed_txt = ocr_text(after)
        print(f'=== {pdf_path.name} (стр. {idx}) ===')
        print(f'OSD: rotate={coarse_rot} deg (conf={osd_conf:.2f}), fine skew={skew_deg:+.2f} deg')
        print(f'Сохранено: {before_path}, {after_path}, {compare_path}')
        print('--- OCR ДО ---')
        print('\n'.join(l for l in raw_txt.splitlines() if l.strip())[:800])
        print('--- OCR ПОСЛЕ ---')
        print('\n'.join(l for l in fixed_txt.splitlines() if l.strip())[:800])
        print()

    leveled_pdf_path = out_dir / f'{stem}_leveled.pdf'
    out_pdf.save(str(leveled_pdf_path))
    out_pdf.close()
    print(f'Выровненный PDF: {leveled_pdf_path}\n')


def main() -> None:
    parser = argparse.ArgumentParser(description='Preview orientation & deskew correction on scanned PDFs.')
    parser.add_argument('files', nargs='*', type=Path, default=list(DEFAULT_FILES))
    parser.add_argument('--out', type=Path, default=OUT_DIR)
    parser.add_argument('--dpi', type=int, default=300)
    args = parser.parse_args()
    for path in args.files:
        process_pdf(path, args.out, dpi=args.dpi)


if __name__ == '__main__':
    main()
