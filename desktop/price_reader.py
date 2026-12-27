"""Read Stop Loss / Entry / Take Profit from the coloured price labels on a TradingView
screenshot's right-hand price axis. Local only: colour detection (numpy) + Tesseract OCR.

    red label   -> stop loss
    grey label  -> entry
    green label -> take profit
    anything else (blue VWAP, black current price, orange, …) is ignored.

Nothing is guessed: every readable label is returned, and the caller lets the user pick
when there is more than one of a colour.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage


NUMPY_MISSING = ("Reading screenshots needs a part of Afterbell Journal (numpy) that Windows didn't let open on this PC "
                 "(Smart App Control or an antivirus can block it). Everything else works. Type the prices and times "
                 "in yourself, or reinstall Afterbell Journal.")


class NumpyMissing(ImportError):
    """numpy couldn't be loaded: only reading screenshots needs it. str() is NUMPY_MISSING."""


def load_numpy():
    """numpy, loaded the first time a screenshot is read rather than when the app opens: when Windows blocks one of
    its files (Smart App Control), the app still opens and only reading screenshots says why it can't. Raises
    NumpyMissing."""
    try:
        import numpy
    except (ImportError, OSError) as e:   # (a blocked DLL is an ImportError, or an OSError)
        raise NumpyMissing(NUMPY_MISSING) from e
    return numpy


class LazyNumpy:
    """Stands in for numpy as a module's `np` until it is first used, then puts numpy itself there."""

    def __init__(self, module_globals: dict):
        self._globals = module_globals

    def __getattr__(self, name: str):
        numpy = load_numpy()
        self._globals["np"] = numpy
        return getattr(numpy, name)


np = LazyNumpy(globals())

FIELDS = {"stop": "Stop loss", "entry": "Entry", "target": "Take profit"}
_COLOUR_FIELD = {"red": "stop", "grey": "entry", "green": "target"}
MIN_CONFIDENCE = 70  # Tesseract word confidence (0–100) needed to trust a reading
TESSERACT_MISSING = "TESSERACT_MISSING"   # the error when Tesseract isn't installed (all three readers)

TESSERACT_PLACES = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
]
INSTALL_HELP = (
    "Reading prices from screenshots needs the free Tesseract OCR program (works offline).\n\n"
    "To install it:\n"
    "1. Open the Start menu, type “cmd” and open Command Prompt.\n"
    "2. Paste this and press Enter:\n"
    "      winget install UB-Mannheim.TesseractOCR\n"
    "3. Click Yes if Windows asks to allow changes, and wait for “Successfully installed”.\n"
    "4. Close and reopen Afterbell Journal.\n\n"
    "(Or download the Windows installer from github.com/UB-Mannheim/tesseract/wiki and keep the "
    "default install folder.)"
)


@dataclass
class Label:
    colour: str
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 in image pixels
    value: float | None = None      # None = couldn't be read confidently
    text: str = ""
    why: str = ""                   # reason it couldn't be read


@dataclass
class ReadResult:
    values: dict[str, list[float]] = field(default_factory=lambda: {k: [] for k in FIELDS})
    unreadable: dict[str, int] = field(default_factory=lambda: {k: 0 for k in FIELDS})
    labels: list[Label] = field(default_factory=list)
    error: str = ""  # whole-run problem, e.g. Tesseract missing / no price axis found


def find_tesseract() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    return next((p for p in TESSERACT_PLACES if os.path.exists(p)), None)


# ---- image analysis -------------------------------------------------------------------

def to_array(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h = img.width(), img.height()
    raw = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())
    return raw[:, : w * 3].reshape(h, w, 3).copy()


def _classes(px: np.ndarray, background: np.ndarray) -> dict[str, np.ndarray]:
    """Boolean masks per label colour for an (h, w, 3) block."""
    f = px.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    mx, mn = f.max(-1), f.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    hue = np.zeros_like(mx)
    d = np.maximum(mx - mn, 1e-6)
    hue = np.where(mx == r, ((g - b) / d) % 6, hue)
    hue = np.where(mx == g, (b - r) / d + 2, hue)
    hue = np.where(mx == b, (r - g) / d + 4, hue)
    hue = hue * 60
    near_bg = np.abs(px.astype(np.int16) - background.astype(np.int16)).sum(-1) <= 18
    return {
        "red": (sat > 0.45) & (mx > 0.45) & ((hue < 15) | (hue > 340)),
        "green": (sat > 0.35) & (mx > 0.35) & (hue > 85) & (hue < 175),
        # mid grey that isn't the chart / axis background (darker greys are session shading)
        "grey": (sat < 0.22) & (mx > 0.4) & (mx < 0.85) & ~near_bg,
    }


def _bands(rows: np.ndarray, min_h: int, max_h: int) -> list[tuple[int, int]]:
    out, start = [], None
    for y, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            if min_h <= y - start <= max_h:
                out.append((start, y))
            start = None
    return out


def find_labels(a: np.ndarray) -> list[Label]:
    """Price-axis labels of the colours we care about, top to bottom."""
    h, w = a.shape[:2]
    strip_w = max(40, int(w * 0.07))
    x0 = w - strip_w
    strip = a[:, x0:]
    # most common colour in the strip = axis background
    q = (strip // 8).reshape(-1, 3)
    vals, counts = np.unique(q, axis=0, return_counts=True)
    background = vals[counts.argmax()] * 8 + 4
    masks = _classes(strip, background)
    min_h, max_h = 8, max(48, int(h * 0.06))
    candidates: list[Label] = []
    for colour, m in masks.items():
        # the white price text breaks a label's colour up, so only ask for a short run per row
        rows = m.sum(1) >= max(8, int(strip_w * 0.06))
        for y0, y1 in _bands(rows, min_h, max_h):
            # measure the width on the label's solid top and bottom edges (no text there)
            edge = np.concatenate([m[y0:y0 + 2], m[y1 - 2:y1]])
            cols = edge.mean(0) >= 0.5
            # rightmost contiguous run of label-coloured columns
            xs = np.flatnonzero(cols)
            if not len(xs):
                continue
            end = xs[-1]
            start = end
            while start - 1 >= 0 and cols[start - 1]:
                start -= 1
            bw, bh = end - start + 1, y1 - y0
            if bw < max(16, 1.4 * bh):
                continue
            if m[y0:y1, start:end + 1].mean() < 0.55:  # a label is mostly solid colour
                continue
            candidates.append(Label(colour, (x0 + start, y0, x0 + end + 1, y1)))
    if not candidates:
        return []
    # labels sit on the price axis, so they share the rightmost right edge; anything
    # ending further left (an indicator table, a coloured box on the chart) is ignored
    right = max(c.box[2] for c in candidates)
    tolerance = max(6, int(w * 0.004))
    labels = [c for c in candidates if c.box[2] >= right - tolerance]
    return sorted(labels, key=lambda c: c.box[1])


# ---- OCR ----------------------------------------------------------------------------------

def _ocr(a: np.ndarray, label: Label, tesseract: str, workdir: str) -> None:
    x0, y0, x1, y1 = label.box
    crop = a[y0:y1, x0:x1].astype(np.float32)
    lum = crop @ np.array([0.299, 0.587, 0.114], np.float32)
    bg = np.median(lum)
    text = np.abs(lum - bg) > 55  # text pixels contrast with the label colour
    if not text.any():
        label.why = "no text"
        return
    # a label running off the image edge has its price cut off — don't trust it
    if x1 >= a.shape[1] - 1 and text[:, -2:].any():
        label.why = "cut off at the edge of the screenshot"
        return
    # dark text on white, softly (keeps the digit shapes), with a white margin
    contrast = max(float(np.abs(lum - bg).max()), 1.0)
    soft = np.clip(255 - np.abs(lum - bg) / contrast * 255 * 1.6, 0, 255).astype(np.uint8)
    hard = np.where(text, 0, 255).astype(np.uint8)
    # Small screen text is easy to misread (5 vs 9), so read the label many ways — two
    # ink extractions, several sizes and thresholds, stacked into one image and read in a
    # single OCR call — and only accept a clear majority. Otherwise the field is left blank.
    variants = []
    for ink in (soft, hard):
        ink = np.ascontiguousarray(np.pad(ink, 10, constant_values=255))
        base = QImage(ink.data, ink.shape[1], ink.shape[0], ink.shape[1], QImage.Format_Grayscale8).copy()
        for scale in (3, 4, 5, 6, 8):
            for smooth in (True, False):
                big = base.scaled(base.width() * scale, base.height() * scale, Qt.KeepAspectRatio,
                                  Qt.SmoothTransformation if smooth else Qt.FastTransformation)
                g = to_array(big)[..., 0]
                for cut in (128, 170):
                    variants.append(np.where(g < cut, 0, 255).astype(np.uint8))
    width = max(v.shape[1] for v in variants)
    gap = np.full((40, width), 255, np.uint8)
    rows = []
    for v in variants:
        rows += [np.pad(v, ((0, 0), (0, width - v.shape[1])), constant_values=255), gap]
    sheet = np.ascontiguousarray(np.vstack(rows))
    path = os.path.join(workdir, f"label_{y0}.png")
    QImage(sheet.data, sheet.shape[1], sheet.shape[0], sheet.shape[1], QImage.Format_Grayscale8).save(path)
    readings = _tesseract_lines(tesseract, path)
    label.text = max(readings, key=lambda r: r[1])[0] if readings else ""
    confident = [t.replace(",", "") for t, c in readings
                 if c >= MIN_CONFIDENCE and re.fullmatch(r"\d+(\.\d+)?", t.replace(",", ""))]
    if not confident:
        label.why = "couldn't read it clearly"
        return
    votes = sorted(((confident.count(t), t) for t in set(confident)), reverse=True)
    (top, best), runner_up = votes[0], votes[1][0] if len(votes) > 1 else 0
    if top < 3 or top < 0.5 * len(confident) or top < 1.5 * runner_up:
        label.why = "readings disagreed (" + " / ".join(t for _, t in votes[:3]) + ")"
        return
    label.value = float(best)


def _tesseract_lines(tesseract: str, path: str) -> list[tuple[str, float]]:
    """[(text, lowest word confidence)] for each line of digits in the image."""
    try:
        run = subprocess.run(
            [tesseract, os.path.basename(path), "stdout", "--psm", "6", "-c", "tessedit_char_whitelist=0123456789.,",
             "-c", "load_system_dawg=0", "-c", "load_freq_dawg=0", "tsv"],
            capture_output=True, text=True, timeout=30,
            cwd=os.path.dirname(path),   # Tesseract can't open every folder by its name (a user called Łukasz)
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    lines: dict[tuple, list[tuple[str, float]]] = {}
    for line in run.stdout.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 12 and parts[11].strip():
            key = (parts[2], parts[3], parts[4])  # block, paragraph, line
            lines.setdefault(key, []).append((parts[11].strip(), float(parts[10])))
    return [("".join(w for w, _ in ws), min(c for _, c in ws)) for ws in lines.values()]


def read_prices(img: QImage) -> ReadResult:
    result = ReadResult()
    if img.isNull():
        result.error = "That image couldn't be opened."
        return result
    tesseract = find_tesseract()
    if not tesseract:
        result.error = TESSERACT_MISSING
        return result
    try:
        load_numpy()
    except NumpyMissing as e:
        result.error = str(e)
        return result
    a = to_array(img)
    result.labels = find_labels(a)
    if not result.labels:
        result.error = "No red, grey or green price labels found on the right-hand price axis."
        return result
    with tempfile.TemporaryDirectory() as workdir:
        for label in result.labels:
            _ocr(a, label, tesseract, workdir)
    for label in result.labels:
        key = _COLOUR_FIELD[label.colour]
        if label.value is None:
            result.unreadable[key] += 1
        elif label.value not in result.values[key]:
            result.values[key].append(label.value)
    return result
