"""Page copies: upright RGB JPEGs made from scans (images, HEIC, TIFF, PDF page 1).

Pillow does the pictures, pillow-heif adds HEIC, and pypdfium2 draws PDF pages. No EXIF is
copied into the JPEG, because it can hold the place where a photo was taken.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PIL import Image, ImageOps

MAX_EDGE = 2400
QUALITY = 85

# pypdfium2 is not thread-safe, and extract draws pages from several threads.
_pdf_lock = threading.Lock()

_TURN = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


class ImageError(Exception):
    """A scan could not be turned into a picture. The message says why, in plain words."""


def _register_heif() -> None:
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except Exception:  # HEIC files then fail with a clear message below; everything else still works
        pass


_register_heif()


def _render_pdf(path: Path) -> Image.Image:
    import pypdfium2

    with _pdf_lock:
        pdf = pypdfium2.PdfDocument(str(path))
        try:
            page = pdf[0]
            width, height = page.get_size()
            scale = MAX_EDGE / max(width, height, 1)
            picture = page.render(scale=scale).to_pil()
            picture.load()
            return picture
        finally:
            pdf.close()


def _to_rgb(picture: Image.Image) -> Image.Image:
    """Any mode to 8-bit RGB. Transparent areas turn white."""
    if picture.mode in ("I;16", "I;16L", "I;16B", "I;16N", "I"):
        # 16-bit grey: keep the top 8 bits instead of clipping everything bright to white
        picture = picture.point(lambda v: v * (1 / 256)).convert("L")
    elif picture.mode == "F":
        picture = picture.convert("L")
    if picture.mode == "P" or "transparency" in picture.info:
        picture = picture.convert("RGBA")
    if picture.mode in ("RGBA", "LA", "PA"):
        picture = picture.convert("RGBA")
        white = Image.new("RGB", picture.size, (255, 255, 255))
        white.paste(picture, mask=picture.getchannel("A"))
        return white
    return picture.convert("RGB")


def _save_jpeg(picture: Image.Image, dest: Path) -> None:
    """Write through a temporary file, so a crash never leaves half a JPEG."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        picture.save(tmp, format="JPEG", quality=QUALITY)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def make_page_copy(scan: Path, dest: Path) -> Path:
    """Write an upright RGB JPEG of the scan (page 1 of a PDF), longest side at most 2400 pixels."""
    scan, dest = Path(scan), Path(dest)
    try:
        if scan.suffix.lower() == ".pdf":
            picture = _render_pdf(scan)
        else:
            with Image.open(scan) as opened:
                opened.load()
                picture = ImageOps.exif_transpose(opened)
                picture.load()
        picture = _to_rgb(picture)
        picture.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)  # only ever shrinks
        _save_jpeg(picture, dest)
    except ImageError:
        raise
    except Exception as exc:
        raise ImageError(f"could not read {scan.name} as a picture ({type(exc).__name__}: {exc})") from exc
    return dest


def rotate_page_copy(dest: Path, degrees: int) -> None:
    """Turn a page copy clockwise by 0, 90, 180 or 270 degrees."""
    if degrees not in (0, 90, 180, 270):
        raise ImageError(f"can only turn a page by 0, 90, 180 or 270 degrees, not {degrees}")
    if degrees == 0:
        return
    dest = Path(dest)
    try:
        with Image.open(dest) as opened:
            turned = opened.transpose(_TURN[degrees])
        _save_jpeg(turned, dest)
    except Exception as exc:
        raise ImageError(f"could not turn {dest.name} ({type(exc).__name__}: {exc})") from exc
