"""Read a trade's entry and exit times from a TradingView screenshot. Local only, like price_reader.py:
colour/shape detection (numpy) + the same free Tesseract OCR.

    1. Find TradingView's trade arrows: blue ↑ = buy, red ↓ = sell (each has a white outline; solid
       triangles from other indicators have none and are ignored).
    2. Under each arrow's candle, read the time printed by the "Candle Times" indicator (HH:mm or HH:mm:ss).
    3. Check it against the chart's bottom time axis: the minutes must agree (whole-hour differences are
       allowed, in case the chart shows another time zone).

Nothing is guessed. A time is only returned when its label is clearly separate from its neighbours, the OCR
readings agree, and the time axis doesn't contradict it. Otherwise the time is None with a reason.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections import deque
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from price_reader import (
    MIN_CONFIDENCE, TESSERACT_MISSING, LazyNumpy, NumpyMissing, find_tesseract, load_numpy, to_array,
)

np = LazyNumpy(globals())   # numpy is loaded the first time a screenshot is read, not when the app opens (price_reader.py)

AXIS_TOLERANCE_MIN = 4  # the label and the time axis must agree to within this many minutes (after whole hours)
# Labels this close to the background colour (e.g. light grey text on a grey chart) can be misread
# (13:37 read as 13:57 in testing), so they're only accepted when the time axis confirms them.
FAINT_CONTRAST = 45
FAINT_HELP = ("the time label is too faint to trust on its own — in Candle Times' settings set "
              "Text colour to white (or black on a light chart)")
_LABEL_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?")


@dataclass
class Arrow:
    side: str            # "buy" or "sell"
    x: int               # centre column (the execution's candle)
    top: int
    bottom: int
    time: str | None = None   # "HH:MM" read from the Candle Times label, or None
    why: str = ""             # why the time couldn't be read
    axis_time: str = ""       # what the bottom time axis says (for messages), "" if unreadable


@dataclass
class TimeRead:
    value: str | None = None  # "HH:MM", or None = leave the box blank
    why: str = ""
    arrow: Arrow | None = None


@dataclass
class TimeReadResult:
    entry: TimeRead = field(default_factory=TimeRead)
    exit: TimeRead = field(default_factory=TimeRead)
    arrows: list[Arrow] = field(default_factory=list)
    note: str = ""   # e.g. which arrows were used when there were more than two
    error: str = ""  # whole-run problem: no arrows found, Tesseract missing, …


# ---- colours and shapes ---------------------------------------------------------------

def _hsv(px: np.ndarray):
    f = px.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    mx, mn = f.max(-1), f.min(-1)
    d = np.maximum(mx - mn, 1e-6)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    hue = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) * 60
    return hue, sat, mx


def _components(mask: np.ndarray, max_pixels: int = 2000) -> list[tuple[np.ndarray, np.ndarray]]:
    """8-connected blobs of a boolean mask as (ys, xs). Blobs bigger than max_pixels (lines, boxes) are skipped."""
    seen = np.zeros_like(mask, dtype=bool)
    h, w = mask.shape
    out = []
    for y0, x0 in np.argwhere(mask):
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        queue, ys, xs, too_big = deque([(y0, x0)]), [], [], False
        while queue:
            y, x = queue.popleft()
            if not too_big:
                ys.append(y)
                xs.append(x)
                too_big = len(ys) > max_pixels
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((ny, nx))
        if not too_big:
            out.append((np.array(ys), np.array(xs)))
    return out


def find_arrows(a: np.ndarray) -> list[Arrow]:
    """TradingView execution arrows, left to right."""
    hue, sat, val = _hsv(a)
    white = a.min(-1) >= 215
    masks = {
        "buy": (sat > 0.55) & (val > 0.6) & (hue > 205) & (hue < 240),               # TradingView blue
        "sell": (sat > 0.55) & (val > 0.6) & ((hue < 12) | (hue > 345)),             # TradingView red
    }
    arrows = []
    for side, mask in masks.items():
        for ys, xs in _components(mask):
            y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
            bh, bw = y1 - y0 + 1, x1 - x0 + 1
            if not (8 <= bh <= 40 and 5 <= bw <= 28 and 1.05 <= bh / bw <= 3.2) or len(ys) < 25:
                continue
            widths = np.bincount(ys - y0, minlength=bh)
            third = max(1, bh // 3)
            top, bottom = widths[:third].mean(), widths[-third:].mean()
            # an arrow is a wide head on a narrow shaft: up = head at the top, down = head at the bottom
            pointing = "up" if top > 1.6 * bottom else "down" if bottom > 1.6 * top else ""
            if pointing != ("up" if side == "buy" else "down"):
                continue
            # white outline hugging the arrow (other indicators' solid triangles don't have one)
            ry0, ry1, rx0, rx1 = max(0, y0 - 2), min(a.shape[0], y1 + 3), max(0, x0 - 2), min(a.shape[1], x1 + 3)
            ring = ~mask[ry0:ry1, rx0:rx1]
            if white[ry0:ry1, rx0:rx1][ring].sum() < 0.8 * (bh + bw):
                continue
            arrows.append(Arrow(side, int(round((x0 + x1) / 2)), int(y0), int(y1)))
    return sorted(arrows, key=lambda r: r.x)


# ---- OCR -----------------------------------------------------------------------------

def _tesseract_words(tesseract: str, path: str, whitelist: str, psm: str) -> list[dict]:
    """Words with their box and confidence."""
    try:
        run = subprocess.run(
            [tesseract, os.path.basename(path), "stdout", "--psm", psm, "-c", f"tessedit_char_whitelist={whitelist}",
             "-c", "load_system_dawg=0", "-c", "load_freq_dawg=0", "tsv"],
            capture_output=True, text=True, timeout=30,
            cwd=os.path.dirname(path),   # as in price_reader.py
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    words = []
    for line in run.stdout.splitlines()[1:]:
        p = line.split("\t")
        if len(p) == 12 and p[11].strip():
            words.append({"text": p[11].strip(), "conf": float(p[10]), "x": int(p[6]), "y": int(p[7]),
                          "w": int(p[8]), "h": int(p[9]), "line": (p[2], p[3], p[4])})
    return words


def _save_gray(arr: np.ndarray, path: str):
    arr = np.ascontiguousarray(arr.astype(np.uint8))
    QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1], QImage.Format_Grayscale8).save(path)


def _scaled_variants(ink: np.ndarray, scales=(3, 4, 5, 6)) -> list[np.ndarray]:
    ink = np.ascontiguousarray(np.pad(ink, 8, constant_values=255).astype(np.uint8))
    base = QImage(ink.data, ink.shape[1], ink.shape[0], ink.shape[1], QImage.Format_Grayscale8).copy()
    out = []
    for scale in scales:
        for smooth in (True, False):
            big = base.scaled(base.width() * scale, base.height() * scale, Qt.KeepAspectRatio,
                              Qt.SmoothTransformation if smooth else Qt.FastTransformation)
            g = to_array(big)[..., 0]
            for cut in (128, 170):
                out.append(np.where(g < cut, 0, 255).astype(np.uint8))
    return out


def _read_label(crop: np.ndarray, text_mask: np.ndarray, tesseract: str, workdir: str,
                tag: str) -> tuple[str | None, str]:
    """('HH:MM', '') when the many readings of the label clearly agree, else (None, reason).
    crop: the label's pixels; text_mask: which of them are text (anything else is blanked out)."""
    lum = crop.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    diff = np.where(text_mask, np.abs(lum - np.median(lum[~text_mask]) if (~text_mask).any() else 0), 0)
    contrast = max(float(diff.max()), 1.0)
    soft = np.clip(255 - diff / contrast * 255 * 1.4, 0, 255)  # keeps the anti-aliased glyph edges
    hard = np.where(text_mask, 0, 255)
    variants = []
    for ink in (soft, hard):
        variants += _scaled_variants(ink)
    width = max(v.shape[1] for v in variants)
    gap = np.full((30, width), 255, np.uint8)
    rows = []
    for v in variants:
        rows += [np.pad(v, ((0, 0), (0, width - v.shape[1])), constant_values=255), gap]
    path = os.path.join(workdir, f"label_{tag}.png")
    _save_gray(np.vstack(rows), path)
    lines: dict[tuple, list[dict]] = {}
    for wd in _tesseract_words(tesseract, path, "0123456789:", "6"):
        lines.setdefault(wd["line"], []).append(wd)
    confident = []
    for ws in lines.values():
        text = "".join(w["text"] for w in sorted(ws, key=lambda w: w["x"]))
        m = _LABEL_RE.fullmatch(text)
        if m and min(w["conf"] for w in ws) >= MIN_CONFIDENCE:
            confident.append(f"{m.group(1)}:{m.group(2)}")
    if not confident:
        return None, "couldn't read the time under the arrow clearly"
    votes = sorted(((confident.count(t), t) for t in set(confident)), reverse=True)
    (top, best), runner_up = votes[0], votes[1][0] if len(votes) > 1 else 0
    if top < 3 or top < 0.5 * len(confident) or top < 1.5 * runner_up:
        return None, "readings of the time under the arrow disagreed (" + " / ".join(t for _, t in votes[:3]) + ")"
    return best, ""


def _label_under(a: np.ndarray, arrow: Arrow, axis_top: int, tesseract: str, workdir: str) -> tuple[str | None, str]:
    """Find the Candle Times label centred under the arrow's candle and read it."""
    h, w = a.shape[:2]
    half = 48
    x0, x1 = max(0, arrow.x - half), min(w, arrow.x + half + 1)
    y0, y1 = arrow.bottom + 1, min(axis_top, arrow.bottom + 260)
    if y1 - y0 < 8:
        return None, "no room under the arrow for a time label"
    region = a[y0:y1, x0:x1]
    hue, sat, val = _hsv(region)
    lum = region.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    background = np.median(lum, axis=1, keepdims=True)  # per row: the chart background there
    cx = arrow.x - x0
    # Label text is greyish (not coloured) and either lighter or darker than the background. The two are
    # tried separately so that black candles don't merge with light text (and white candle bodies with dark).
    grey = sat < 0.25
    reasons = []
    for ink in (grey & (lum > background + 14), grey & (lum < background - 14)):
        value, why = _scan_label(region, lum, background, ink, cx, half, arrow, tesseract, workdir)
        if value:
            return value, why
        reasons.append(why)
    order = ["overlap", "readings", "couldn't read", "centred", "no readable"]
    return None, min(reasons, key=lambda r: next((i for i, k in enumerate(order) if k in r), len(order)))


def _scan_label(region, lum, background, ink, cx, half, arrow, tesseract, workdir) -> tuple[str | None, str]:
    rows = ink[:, max(0, cx - 14):cx + 15].sum(1) >= 2
    saw_text = False
    start = None
    for y, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            band_h, band = y - start, (start, y)
            start = None
            if not 5 <= band_h <= 16:
                continue
            cols = ink[band[0]:band[1]].any(0)
            # the run of text columns around the candle, allowing the small gaps between characters
            left = right = cx if cols[cx] else None
            if left is None:
                near = np.flatnonzero(cols[max(0, cx - 4):cx + 5])
                if not len(near):
                    continue
                left = right = max(0, cx - 4) + int(near[0])
            gap = 0
            while left - 1 >= 0 and gap < 3:
                left -= 1
                gap = 0 if cols[left] else gap + 1
            left += gap
            gap = 0
            while right + 1 < len(cols) and gap < 3:
                right += 1
                gap = 0 if cols[right] else gap + 1
            right -= gap
            width, centre = right - left + 1, (left + right) / 2
            saw_text = True
            if width > 2 * half - 4 or left <= 0 or right >= len(cols) - 1:
                return None, ("the time labels overlap here: zoom in on the chart, or set Candle Times' "
                              "“Label every N bars” so the label under the arrow stands alone")
            if width < 12 or abs(centre - cx) > max(5, width * 0.25):
                continue  # not a label centred on this candle
            # only the label's own rows count as text: lines just above or below it are blanked out
            ys, xs = slice(max(0, band[0] - 2), band[1] + 2), slice(max(0, left - 4), right + 5)
            mask = np.zeros_like(ink)
            mask[band[0]:band[1]] = ink[band[0]:band[1]]
            value, why = _read_label(region[ys, xs], mask[ys, xs], tesseract, workdir, f"{arrow.x}_{band[0]}")
            if value:
                text_px = mask[ys, xs]
                contrast = float(np.median(np.abs(lum[ys, xs] - background[ys])[text_px])) if text_px.any() else 0
                return value, "" if contrast >= FAINT_CONTRAST else "faint"
            return None, why
    return None, ("no readable time label under the arrow (missing, covered by candles, or overlapping its "
                  "neighbours — zoom in so the label under the arrow stands alone)" if not saw_text else
                  "no time label centred under the arrow's candle")


# ---- bottom time axis ---------------------------------------------------------------------

def _axis_top(a: np.ndarray) -> int:
    """First row of the bottom time-axis strip (roughly)."""
    return int(a.shape[0] - max(26, a.shape[0] * 0.035))


def read_axis(a: np.ndarray, tesseract: str, workdir: str) -> list[tuple[float, int]]:
    """[(x centre in image pixels, minutes after midnight)] for the time ticks on the bottom axis."""
    h = a.shape[0]
    y0 = _axis_top(a)
    strip = a[y0:h]
    lum = strip.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    ink = np.abs(lum - np.median(lum)) > 20
    ink[ink.mean(1) > 0.5] = False  # full-width lines (chart border) aren't text
    rows = np.flatnonzero(ink.any(1))
    if not len(rows):
        return []
    r0, r1 = rows[0], rows[-1] + 1
    cols = ink[r0:r1].any(0)
    # split the axis into tick labels: runs of text columns separated by wide gaps
    segments, start, gap = [], None, 0
    for x, on in enumerate(list(cols) + [False] * 12):
        if on:
            start = x if start is None else start
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= 10:
                segments.append((start, x - gap + 1))
                start, gap = None, 0
    crops = [(s, e) for s, e in segments if 12 <= e - s <= 90]  # a time tick; not the long crosshair date label
    if not crops:
        return []
    # Each tick is read several ways; the variants of a few ticks share one OCR call (one image row each).
    sheet_rows, owners = [], []
    for i, (s, e) in enumerate(crops):
        crop = np.where(ink[r0:r1, max(0, s - 2):e + 2], 0, 255)
        for v in _scaled_variants(crop, scales=(2, 3, 4)):
            sheet_rows.append(v)
            owners.append(i)
    readings: dict[int, list[int]] = {}
    lines: dict[tuple, list[dict]] = {}
    batch = 60  # rows per OCR image (keeps it well under Tesseract's size limit)
    for b0 in range(0, len(sheet_rows), batch):
        rows_b, owners_b = sheet_rows[b0:b0 + batch], owners[b0:b0 + batch]
        width = max(v.shape[1] for v in rows_b)
        gap_row = np.full((24, width), 255, np.uint8)
        stacked = []
        for v in rows_b:
            stacked += [np.pad(v, ((0, 0), (0, width - v.shape[1])), constant_values=255), gap_row]
        path = os.path.join(workdir, f"axis_{b0}.png")
        _save_gray(np.vstack(stacked), path)
        bounds = np.cumsum([0] + [v.shape[0] + 24 for v in rows_b])
        for wd in _tesseract_words(tesseract, path, "0123456789:APM", "6"):
            row = min(int(np.searchsorted(bounds, wd["y"] + wd["h"] / 2, side="right")) - 1, len(rows_b) - 1)
            lines.setdefault((b0, wd["line"]), []).append({**wd, "owner": owners_b[row]})
    for ws in lines.values():
        text = "".join(w["text"] for w in sorted(ws, key=lambda w: w["x"]))
        # e.g. "01:00PM", "01:00P" (the M is often lost at this size) or "13:00". Tesseract's confidence is
        # unreliable for text this small, so the agreement of the many readings below decides instead.
        m = re.fullmatch(r"(\d{1,2}):([0-5]\d)(?:([AP])[MA]{0,2})?", text)
        if not m:
            continue
        hour, minute, suffix = int(m.group(1)), int(m.group(2)), m.group(3)
        if suffix:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if suffix == "P" else 0)
        elif hour > 23:
            continue
        readings.setdefault(ws[0]["owner"], []).append(hour * 60 + minute)
    ticks = []
    for i, values in readings.items():
        votes = sorted(((values.count(v), v) for v in set(values)), reverse=True)
        (top, best), runner = votes[0], votes[1][0] if len(votes) > 1 else 0
        if top >= 4 and top >= 2 * runner:
            s, e = crops[i]
            ticks.append(((s + e) / 2, best))
    return _consistent(sorted(ticks))


def _consistent(ticks: list[tuple[float, int]]) -> list[tuple[float, int]]:
    """The ticks that lie on one straight time line (the real axis is evenly spaced); at least 3 must agree.
    Misread ticks fall off the line and are dropped. Fewer than 3 in agreement -> [] (no check possible)."""
    best: list[tuple[float, int]] = []
    for i in range(len(ticks)):
        for j in range(i + 1, len(ticks)):
            (xa, ma), (xb, mb) = ticks[i], ticks[j]
            dm = (mb - ma) % 1440
            if not dm or xb - xa < 10:
                continue
            rate = (xb - xa) / dm  # pixels per minute
            inliers = []
            for x, m in ticks:
                expected = xa + ((m - ma + 720) % 1440 - 720) * rate
                if abs(expected - x) <= max(3.0, 2 * rate):
                    inliers.append((x, m))
            if len(inliers) > len(best):
                best = inliers
    # Only trust it when it looks like a real axis: 4+ ticks on round minutes, all one step apart
    # (e.g. every 15 or 30 minutes). Anything less and the check is skipped rather than risk a misread.
    if len(best) < 4 or any(m % 5 for _, m in best):
        return []
    steps = {(b[1] - a[1]) % 1440 for a, b in zip(best, best[1:])}
    base = min(steps)
    if not base or any(s % base for s in steps):
        return []
    return best


def axis_minutes(ticks: list[tuple[float, int]], x: float) -> float | None:
    """The time at column x from the two nearest ticks, or None outside / between unreadable parts."""
    if len(ticks) < 2:
        return None
    for (xa, ma), (xb, mb) in zip(ticks, ticks[1:]):
        if xa <= x <= xb:
            break
    else:
        (xa, ma), (xb, mb) = (ticks[0], ticks[1]) if x < ticks[0][0] else (ticks[-2], ticks[-1])
        if min(abs(x - ticks[0][0]), abs(x - ticks[-1][0])) > xb - xa:
            return None  # too far beyond the readable ticks
    dm = (mb - ma) % 1440
    if not dm or xb == xa:
        return None
    return (ma + (x - xa) * dm / (xb - xa)) % 1440


def _hhmm(minutes: float) -> str:
    m = int(round(minutes)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


# ---- putting it together ---------------------------------------------------------------------

def read_times(img: QImage, direction: str = "") -> TimeReadResult:
    """direction: 'long' / 'short' if the trade's prices already say so (then the entry must be a buy / sell)."""
    result = TimeReadResult()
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
    arrows = [r for r in find_arrows(a) if r.bottom < _axis_top(a)]
    result.arrows = arrows
    if not arrows:
        result.error = "No trade arrows (blue ↑ buy / red ↓ sell) found on this screenshot."
        return result

    # Entry and exit: the last arrow is the exit; the entry is the nearest arrow before it on the other side.
    exit_arrow = arrows[-1]
    entry_arrow = next((r for r in reversed(arrows[:-1]) if r.side != exit_arrow.side), None)
    if direction in ("long", "short"):
        want = "buy" if direction == "long" else "sell"
        if entry_arrow is not None and entry_arrow.side != want:
            entry_arrow = None
        if exit_arrow.side == want:  # the last arrow opens the trade: no exit on this screenshot yet
            entry_arrow, exit_arrow = exit_arrow, None
    if len(arrows) > 2:
        used = [r for r in (entry_arrow, exit_arrow) if r]
        result.note = (f"{len(arrows)} trade arrows on this screenshot — used the last "
                       + " → ".join(f"{r.side}" for r in used))

    with tempfile.TemporaryDirectory() as workdir:
        ticks = read_axis(a, tesseract, workdir)
        offsets = {}
        for key, arrow in (("entry", entry_arrow), ("exit", exit_arrow)):
            read = TimeRead(arrow=arrow)
            setattr(result, key, read)
            if arrow is None:
                read.why = ("no matching buy/sell arrow for the entry" if key == "entry"
                            else "no exit arrow after the entry")
                continue
            value, why = _label_under(a, arrow, _axis_top(a), tesseract, workdir)
            faint = value is not None and why == "faint"
            arrow.time, arrow.why = value, "" if faint else why
            on_axis = axis_minutes(ticks, arrow.x)
            if on_axis is not None:
                arrow.axis_time = _hhmm(on_axis)
            if value is None:
                read.why = why
                continue
            if faint and on_axis is None:
                read.why = arrow.why = FAINT_HELP
                continue
            if on_axis is not None:
                label_min = int(value[:2]) * 60 + int(value[3:])
                diff = (label_min - on_axis + 720) % 1440 - 720
                hours = round(diff / 60)
                if abs(diff - hours * 60) > AXIS_TOLERANCE_MIN:
                    read.why = (f"the label reads {value} but the chart's time axis puts that candle at about "
                                f"{arrow.axis_time}, so it was left blank")
                    arrow.why = read.why
                    continue
                offsets[key] = hours
            read.value = value
        # entry and exit must be off the axis by the same whole hours (same time zone)
        if len(offsets) == 2 and offsets["entry"] != offsets["exit"]:
            for read in (result.entry, result.exit):
                read.value, read.why = None, "entry and exit labels disagree with the time axis by different hours"
    return result
