"""Orientation detection and fine deskew correction for scanned PDF pages."""
from io import BytesIO
from pathlib import Path
import os
import re
import shutil
import subprocess

import numpy as np
from PIL import Image, ImageDraw
import pymupdf


def tesseract_bin() -> str:
    found = shutil.which('tesseract')
    if found:
        return found
    if os.name == 'nt':
        root = Path(__file__).resolve().parents[2]
        candidates = [
            root / 'data/tools/tesseract/tesseract.exe',
            Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Tesseract-OCR/tesseract.exe',
        ]
    else:
        candidates = [Path('/opt/homebrew/bin/tesseract'), Path('/usr/local/bin/tesseract')]
    for candidate in candidates:
        if candidate.is_file():
            os.environ['PATH'] = str(candidate.parent) + os.pathsep + os.environ.get('PATH', '')
            return str(candidate)
    raise RuntimeError('Для сканов установите Tesseract OCR и языковые данные rus и eng.')


def png_bytes(image: Image.Image) -> bytes:
    buf = BytesIO()
    image.save(buf, format='PNG')
    return buf.getvalue()


def detect_coarse_rotation(image: Image.Image) -> tuple[int, float]:
    """Return clockwise rotation (0/90/180/270) needed to upright the page via Tesseract OSD."""
    try:
        proc = subprocess.run(
            [tesseract_bin(), 'stdin', 'stdout', '--psm', '0'],
            input=png_bytes(image),
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return 0, 0.0
    out = proc.stdout.decode(errors='ignore')
    rot_m = re.search(r'Rotate:\s*(\d+)', out)
    conf_m = re.search(r'Orientation confidence:\s*([\d.]+)', out)
    rotate = int(rot_m.group(1)) if rot_m else 0
    conf = float(conf_m.group(1)) if conf_m else 0.0
    if conf < 2.0:
        return 0, conf
    return rotate % 360, conf


def rotate_90s(image: Image.Image, clockwise_deg: int) -> Image.Image:
    mapping = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    return image.transpose(mapping[clockwise_deg]) if clockwise_deg in mapping else image


def _otsu_threshold(gray: np.ndarray) -> int:
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = gray.size
    sum_total = float(np.dot(np.arange(256), hist))
    sum_b = 0.0
    w_b = 0.0
    best_var = -1.0
    best_t = 180
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b = sum_b / w_b
        m_f = (sum_total - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best_var:
            best_var = between
            best_t = t
    return best_t


def estimate_skew(image: Image.Image, max_deg: float = 12.0) -> float:
    """Estimate small tilt angle (CCW degrees to level horizontal text lines)."""
    gray = image.convert('L')
    scale = min(1.0, 1200.0 / max(gray.size))
    if scale < 1.0:
        gray = gray.resize((max(1, int(gray.width * scale)), max(1, int(gray.height * scale))), Image.Resampling.BILINEAR)
    arr = np.asarray(gray, dtype=np.uint8)
    thresh = _otsu_threshold(arr)
    mask = Image.fromarray(((arr < thresh).astype(np.uint8) * 255), mode='L')

    def best_angle(angles: np.ndarray) -> float:
        top_deg, top_var = 0.0, -1.0
        for deg in angles:
            rot = mask.rotate(float(deg), resample=Image.Resampling.NEAREST, fillcolor=0)
            row_sums = np.asarray(rot, dtype=np.uint8).sum(axis=1, dtype=np.float64)
            var = float(np.var(row_sums))
            if var > top_var:
                top_var = var
                top_deg = float(deg)
        return top_deg

    coarse = best_angle(np.linspace(-max_deg, max_deg, 97))
    fine = best_angle(np.linspace(coarse - 0.6, coarse + 0.6, 49))
    return 0.0 if abs(fine) < 0.15 else round(fine, 2)


def deskew_image(image: Image.Image) -> tuple[Image.Image, int, float, float]:
    """Return upright, leveled RGB image along with coarse rotation, OSD confidence, and skew angle."""
    rgb = image.convert('RGB')
    coarse_rot, conf = detect_coarse_rotation(rgb)
    upright = rotate_90s(rgb, coarse_rot)
    skew_deg = estimate_skew(upright)
    if abs(skew_deg) >= 0.15:
        leveled = upright.rotate(skew_deg, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    else:
        leveled = upright
    return leveled, coarse_rot, conf, skew_deg


def render_pdf_page(path: Path | str, page_number: int, *, dpi: int | None = None, max_dim: int | None = None) -> Image.Image:
    """Render a 1-indexed PDF page to an RGB PIL Image via PyMuPDF."""
    with pymupdf.open(str(path)) as doc:
        page = doc[page_number - 1]
        if max_dim:
            zoom = max_dim / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        else:
            pix = page.get_pixmap(dpi=dpi or 300, alpha=False)
        return Image.frombytes('RGB', (pix.width, pix.height), pix.samples)


def deskew_pdf(path: Path, out_path: Path, dpi: int = 300) -> bool:
    """Write a leveled copy of path to out_path if any page is rotated or skewed."""
    changed = False
    out_pdf = pymupdf.open()
    try:
        with pymupdf.open(str(path)) as src:
            for page in src:
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                raw = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
                leveled, coarse_rot, _, skew_deg = deskew_image(raw)
                if coarse_rot or abs(skew_deg) >= 0.15:
                    changed = True
                w, h = page.rect.width, page.rect.height
                if coarse_rot in (90, 270):
                    w, h = h, w
                new_page = out_pdf.new_page(width=w, height=h)
                new_page.insert_image(new_page.rect, stream=png_bytes(leveled))
        if changed:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_pdf.save(str(out_path))
        return changed
    finally:
        out_pdf.close()


def draw_compare_grid(before: Image.Image, after: Image.Image, label_after: str) -> Image.Image:
    """Side-by-side comparison preview with light horizontal reference lines."""
    target_w = 900
    target_h = max(1, int(before.height * (target_w / before.width)))
    b = before.resize((target_w, target_h), Image.Resampling.LANCZOS).copy()
    a = after.resize((target_w, max(1, int(after.height * (target_w / after.width)))), Image.Resampling.LANCZOS).copy()
    for img, label, color in ((b, 'BEFORE (raw)', (180, 20, 20)), (a, f'AFTER ({label_after})', (20, 140, 20))):
        draw = ImageDraw.Draw(img)
        for y in range(120, img.height, 120):
            draw.line((0, y, img.width, y), fill=(210, 230, 255), width=1)
        draw.rectangle((10, 10, 460, 40), fill=(255, 255, 255))
        draw.text((16, 18), label, fill=color)
    canvas = Image.new('RGB', (b.width + 8 + a.width, max(b.height, a.height)), (180, 180, 180))
    canvas.paste(b, (0, 0))
    canvas.paste(a, (b.width + 8, 0))
    return canvas
