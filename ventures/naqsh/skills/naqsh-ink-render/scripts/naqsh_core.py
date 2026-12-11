"""Core of the Naqsh ink engine.

Everything here works in *page space*: pixels of a 1920x1080 page whose origin
is the top-left corner, Y pointing down. A board is a horizontal strip of pages
(scene 0 at x=0, scene 1 at x=1920, ...), rendered at BOARD_SCALE times page
resolution so the camera can push in without blur.

Modules
  trace_text   shaped word -> contour polylines, one group per letter
  Pen          contour -> ordered pen path with constant travel speed
  Ink          shaped text -> ink mask; pen window -> visible ink
  Hand         the marker hand image with a calibrated nib
  Camera       zoom / pan keys with eased motion
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
ASSETS = SKILL / "assets"
ENGINE = HERE

BOARD_SCALE = 1.5  # board pixels per page pixel


# ----------------------------------------------------------------------------
# colours and small helpers
# ----------------------------------------------------------------------------
def hex_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))


def lerp(a, b, t):
    return a + (b - a) * t


def ease_in_out(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def ease_out(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


def smooth_noise(t: float, seed: float = 0.0) -> float:
    """Cheap 1D pseudo-noise in [-1, 1] (sum of incommensurate sines)."""
    return (
        0.55 * math.sin(2.1 * t + seed * 1.7)
        + 0.30 * math.sin(4.7 * t + seed * 3.1 + 1.3)
        + 0.15 * math.sin(9.3 * t + seed * 5.7 + 2.9)
    )


# ----------------------------------------------------------------------------
# text tracing (HarfBuzz through Node when present, FontTools otherwise)
# ----------------------------------------------------------------------------
_TRACE_CACHE: dict[str, dict] = {}


def _trace_cache_path(key: str) -> Path:
    d = Path(os.environ.get("NAQSH_CACHE", Path.cwd() / "build" / "trace"))
    d.mkdir(parents=True, exist_ok=True)
    return d / (key + ".json")




def trace_text(text: str, font_path: str, size: float, origin=(0.0, 0.0)) -> dict:
    """Trace a run of text. Returns contours (page space), metrics, per-letter map.

    The result is cached on disk by (text, font mtime, size) because tracing is
    the slowest step of building a project.
    """
    font_path = str(Path(font_path).resolve())
    # the version tag invalidates caches from earlier tracer revisions
    key_src = f"hb2|{text}|{font_path}|{os.path.getmtime(font_path):.0f}|{size:.3f}"
    key = hashlib.sha1(key_src.encode("utf-8")).hexdigest()[:20]
    if key in _TRACE_CACHE:
        return _TRACE_CACHE[key]
    cache_file = _trace_cache_path(key)
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            _TRACE_CACHE[key] = data
            return data
        except Exception:
            pass

    plan = {
        "font": font_path,
        "text": text,
        "size": size,
        "originX": origin[0],
        "originY": origin[1],
    }
    tmp = cache_file.with_suffix(".plan.json")
    tmp.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    out_tmp = cache_file.with_suffix(".out.json")

    proc = subprocess.run(
        [sys.executable, str(ENGINE / "naqsh_engine" / "word_trace.py"), str(tmp), str(out_tmp)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"text tracing failed for {text!r}: {proc.stderr[-800:]}")
    data = json.loads(out_tmp.read_text(encoding="utf-8"))
    data["tracer"] = "harfbuzz"
    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for p in (tmp, out_tmp):
        if p.exists():
            p.unlink()
    _TRACE_CACHE[key] = data
    return data


# ----------------------------------------------------------------------------
# pen path
# ----------------------------------------------------------------------------
def polyline_length(points):
    if len(points) < 2:
        return 0.0, [0.0]
    cum = [0.0]
    for i in range(1, len(points)):
        cum.append(cum[-1] + math.dist(points[i - 1], points[i]))
    return cum[-1], cum


def point_at(points, cum, target):
    total = cum[-1]
    if total <= 0:
        return tuple(points[0])
    target = max(0.0, min(total, target))
    lo, hi = 0, len(cum) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if cum[mid] <= target:
            lo = mid
        else:
            hi = mid
    seg = cum[hi] - cum[lo] or 1e-9
    t = (target - cum[lo]) / seg
    a, b = points[lo], points[hi]
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def resample(points, step=1.4):
    """Constant-spacing resampling of a polyline."""
    total, cum = polyline_length(points)
    if total <= 0:
        return [tuple(points[0])]
    n = max(1, int(round(total / step)))
    out = []
    for i in range(n + 1):
        out.append(point_at(points, cum, total * i / n))
    return out


@dataclass
class Stroke:
    points: list  # resampled, page space (the pen path)
    length: float
    letter: int = -1
    start: tuple = (0, 0)
    end: tuple = (0, 0)
    lifted: bool = False  # pen leaves the board after this stroke
    contour: list | None = None  # the filled outline this stroke writes
    closed: bool = False


@dataclass
class PenText:
    """A shaped run of text as an ordered list of strokes."""

    text: str
    size: float
    contours: list
    strokes: list = field(default_factory=list)
    width: float = 0.0
    origin: tuple = (0.0, 0.0)
    tracer: str = ""

    @classmethod
    def build(cls, text, font_path, size, origin=(0, 0), jitter=0.0, step=1.4,
              align="center", x_hint=None):
        """Lay a run out at (x_hint-aligned x, origin[1]) and build pen strokes.

        HarfBuzz already returns glyphs in visual order plus per-letter groups,
        so this reads them from right to left (Arabic reading order) and emits
        one letter index per written letter, dots included.
        """
        data = trace_text(text, font_path, size, origin=(0, 0))
        if x_hint is None:
            x0 = origin[0]
        elif align == "center":
            x0 = x_hint - data["width"] / 2
        elif align == "right":
            x0 = x_hint - data["width"]
        else:
            x0 = x_hint
        y0 = origin[1]
        dx, dy = x0, y0
        shift_contour = lambda c: [(x + dx, y + dy) for x, y in c]
        contours = [shift_contour(c) for c in data["contours"]]
        pt = cls(text=text, size=size, contours=contours, width=data["width"],
                 origin=(x0, y0), tracer=data.get("tracer", "harfbuzz"))
        groups = data.get("groups") or [{"contours": contours}]
        # right-to-left: the tracer lists groups left-to-right
        strokes = []
        for letter_idx, grp in enumerate(reversed(groups)):
            for ci, contour in enumerate(grp["contours"]):
                page = shift_contour(contour)
                if len(page) < 3:
                    continue
                # enter at the rightmost point (Arabic runs right to left)
                start_idx = max(range(len(page)), key=lambda k: page[k][0] - page[k][1] * 0.5)
                page = page[start_idx:] + page[:start_idx] + [page[start_idx]]
                if jitter:
                    page = [
                        (x + smooth_noise(k * 0.05, letter_idx + ci * 3) * jitter,
                         y + smooth_noise(k * 0.05, letter_idx + ci * 3 + 9) * jitter)
                        for k, (x, y) in enumerate(page)
                    ]
                pts_r = resample(page, step)
                total, _ = polyline_length(pts_r)
                if total < 0.7:
                    continue
                strokes.append(Stroke(points=pts_r, length=total, letter=letter_idx,
                                      start=pts_r[0], end=pts_r[-1],
                                      contour=pts_r, closed=True))
        # lift the pen whenever the next stroke belongs to another letter
        for i, st in enumerate(strokes):
            nxt = strokes[i + 1] if i + 1 < len(strokes) else None
            st.lifted = nxt is None or nxt.letter != st.letter
        pt.strokes = strokes
        return pt

    @property
    def height(self):
        if not self.strokes:
            return self.size
        ys = [p[1] for s in self.strokes for p in s.points]
        return max(ys) - min(ys)


def shape_path(points, step=1.4):
    """A plain polyline (arrow, frame, icon path) -> one Stroke."""
    pts_r = resample(points, step)
    total, _ = polyline_length(pts_r)
    st = Stroke(points=pts_r, length=total, start=pts_r[0], end=pts_r[-1], lifted=True)
    return st


def quadratic(p0, p1, p2, n=60):
    return [
        (
            (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
            (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1],
        )
        for t in (i / n for i in range(n + 1))
    ]


def cubic(p0, p1, p2, p3, n=72):
    out = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        out.append(
            (
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            )
        )
    return out


def wobble(points, amp=1.6, seed=0.0):
    if amp <= 0:
        return points
    out = []
    acc = 0.0
    prev = points[0]
    for i, p in enumerate(points):
        acc += math.dist(prev, p)
        prev = p
        n1 = smooth_noise(acc * 0.02, seed)
        n2 = smooth_noise(acc * 0.02 + 40, seed + 3)
        # perpendicular offset
        if i + 1 < len(points):
            dx, dy = points[i + 1][0] - p[0], points[i + 1][1] - p[1]
        else:
            dx, dy = p[0] - points[i - 1][0], p[1] - points[i - 1][1]
        L = math.hypot(dx, dy) or 1
        out.append((p[0] - dy / L * n1 * amp, p[1] + dx / L * n1 * amp + n2 * amp * 0.25))
    return out


# ----------------------------------------------------------------------------
# ink: the shaped run rasterised once, revealed by the pen window
# ----------------------------------------------------------------------------
class LetterInk:
    """One letter of a text run: its contour loops, centroid and glyph mask.

    Rendering a letter happens in two acts, the way an illustrator works on a
    whiteboard: the marker first traces the outline (a thin band riding the pen
    point), then the pen sweeps the interior to colour it in. `visible()`
    returns the union of the two for a given (outline, fill) progress pair.
    """

    def __init__(self, loops, centroid, nib_half=2.0):
        self.loops = loops  # list of closed polylines (page space)
        self.centroid = centroid
        pts = [p for loop in loops for p in loop]
        if not pts:
            pts = [(0.0, 0.0), (1.0, 1.0)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        # The nib spans the whole stroke, which is font-dependent (calligraphic
        # faces reach ~0.12 of the size), so let the caller pass the nib size
        # and pad the letter raster by it.
        pad = max(12.0, nib_half + 4)
        self.box = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
        w = int(math.ceil(self.box[2] - self.box[0]))
        h = int(math.ceil(self.box[3] - self.box[1]))
        # even-odd fill of all loops = the letter's ink area
        ss = 2
        acc = np.zeros((h * ss, w * ss), dtype=bool)
        for loop in loops:
            if len(loop) < 3:
                continue
            m = Image.new("L", (w * ss, h * ss), 0)
            d = ImageDraw.Draw(m)
            poly = [((x - self.box[0]) * ss, (y - self.box[1]) * ss) for x, y in loop]
            d.polygon(poly, fill=255)
            acc ^= np.asarray(m) > 127
        self.mask = Image.fromarray((acc * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
        self.size = (w, h)

    def outline_window(self, trail_points, nib):
        m = Image.new("L", self.size, 0)
        d = ImageDraw.Draw(m)
        ox, oy = self.box[0], self.box[1]
        if len(trail_points) > 1:
            path = [(x - ox, y - oy) for x, y in trail_points]
            d.line(path, fill=255, width=max(1, int(round(nib * 2))), joint="curve")
        for p in trail_points[:1] + trail_points[-1:]:
            px, py = p[0] - ox, p[1] - oy
            d.ellipse([px - nib, py - nib, px + nib, py + nib], fill=255)
        return m

    def fill_window(self, q, start_angle, direction, bleed=1.18):
        """Radial sweep from the letter centroid, clipped by the glyph later."""
        m = Image.new("L", self.size, 0)
        if q <= 0:
            return m
        d = ImageDraw.Draw(m)
        cx = (self.centroid[0] - self.box[0])
        cy = (self.centroid[1] - self.box[1])
        r = max(self.size) * bleed
        a0 = math.degrees(start_angle)
        a1 = a0 + direction * min(1.0, q) * 360.0
        lo, hi = (a0, a1) if a1 >= a0 else (a1, a0)
        if hi - lo < 0.4:
            hi = lo + 0.4
        d.pieslice([cx - r, cy - r, cx + r, cy + r], lo, hi, fill=255)
        return m


class InkArt:
    """A text run seen as letters, each with outline and fill progress.

    `layout(progress)` expects {global_progress 0..1} and returns an RGBA patch
    plus its page-space offset, ready to composite. Outline progress is spread
    over the letters by ink length; fill follows each letter's outline.
    """

    @property
    def PAD(self):
        # The run raster starts at the glyphs' own top-left (self.bbox), so
        # letter rasters must be shifted by that same origin, not by self.box.
        return 0

    def __init__(self, pen_text: PenText, color=(31, 39, 43), fill_color=None, nib=None):
        self.pen_text = pen_text
        self.color = color
        self.fill_color = fill_color or color
        self.nib = nib or max(2.0, pen_text.size * 0.030)
        nib_half = self.nib / 2 + 3
        self.letters = []
        self.letter_len = []
        self.loop_refs = []   # page-space loops per letter (used for hit tests)
        self.stroke_refs = [] # page-space stroke objects per letter
        # group strokes into letters
        groups: dict[int, list[Stroke]] = {}
        for st in pen_text.strokes:
            groups.setdefault(st.letter, []).append(st)
        pts_all = [p for c in pen_text.contours for p in c] or [(0.0, 0.0), (1.0, 1.0)]
        self.bbox = (min(p[0] for p in pts_all), min(p[1] for p in pts_all),
                     max(p[0] for p in pts_all), max(p[1] for p in pts_all))
        # The run raster is exactly the glyph bounds (the nib is inside the
        # letters' own padding); its origin is self.bbox.
        self.size = (int(math.ceil(self.bbox[2] - self.bbox[0])) + 1,
                     int(math.ceil(self.bbox[3] - self.bbox[1])) + 1)
        for li in sorted(groups):
            loops = [st.contour for st in groups[li] if st.contour]
            pts = [p for loop in loops for p in loop]
            self.loop_refs.append(loops)
            self.stroke_refs.append(groups[li])
            if not pts:
                continue
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            lk = LetterInk(loops, (cx, cy), nib_half=nib_half)
            # every letter gets its own raster, offset into the run
            start_angle = math.atan2(loops[0][0][1] - cy, loops[0][0][0] - cx)
            self.letters.append((lk, self.bbox[:2], start_angle))
            self.letter_len.append(sum(polyline_length(l)[0] for l in loops))
            self.stroke_refs.append(groups[li])
        self.total_len = sum(self.letter_len) or 1.0

    def pen_point(self, progress):
        """Where the nib is at a global outline progress (0..1)."""
        target = self.total_len * min(1.0, max(0.0, progress))
        acc = 0.0
        for st in self.pen_text.strokes:
            if target <= acc + st.length:
                if not st.contour:
                    return st.start
                total, cum = polyline_length(st.contour)
                return point_at(st.contour, cum, (target - acc))
            acc += st.length
        last = self.pen_text.strokes[-1]
        return last.contour[-1] if last.contour else last.end

    def visible(self, outline_progress, fill_progress=None, nib=None):
        """RGBA patch of the text at the given outline/fill progress."""
        nib = nib or self.nib
        patch = Image.new("RGBA", self.size, (0, 0, 0, 0))
        # Letters are written one at a time: letter k owns the slice
        # [k/n, (k+1)/n) of the outline progress. That keeps each letter's
        # outline and fill acts clearly separate for the viewer.
        n = len(self.letters) or 1
        u = min(1.0, max(0.0, outline_progress)) * n
        for i, (lk, _offset, angle) in enumerate(self.letters):
            local = min(1.0, max(0.0, u - i))
            if local <= 0:
                continue
            llen = self.letter_len[i] or 1.0
            # outline trail for this letter
            trail = []
            rem = llen * local
            for st in [s for s in self.pen_text.strokes if s.letter == i]:
                if not st.contour:
                    continue
                total, cum = polyline_length(st.contour)
                take = min(total, max(0.0, rem))
                if take > 0:
                    n = max(2, int(take / 1.0) + 1)
                    trail.extend(point_at(st.contour, cum, take * k / (n - 1)) for k in range(n))
                rem -= total
                if rem <= 0:
                    break
            outline = lk.outline_window(trail, nib) if trail else Image.new("L", lk.size, 0)
            # fill once the outline is complete
            q = 0.0
            if fill_progress is not None:
                q = float(fill_progress[i]) if isinstance(fill_progress, (list, tuple)) else float(fill_progress)
            glyph = np.asarray(lk.mask)
            a_out = np.asarray(outline)
            if q > 0:
                fw = np.asarray(lk.fill_window(q, angle, 1.0))
                a_out = np.maximum(a_out, np.minimum(fw, glyph))
            alpha = np.minimum(a_out, glyph).astype(np.uint8)
            if alpha.max() == 0:
                continue
            a_im = Image.fromarray(alpha)
            layer = Image.new("RGBA", lk.size, self.color + (0,))
            layer.putalpha(a_im)
            px = int(round(lk.box[0] - self.bbox[0]))
            py = int(round(lk.box[1] - self.bbox[1]))
            # alpha_composite needs the source to fit inside the patch: crop if
            # a letter's padded box pokes past the run's bounds.
            sx0 = max(0, -px)
            sy0 = max(0, -py)
            sx1 = min(layer.width, patch.width - px)
            sy1 = min(layer.height, patch.height - py)
            if sx1 <= sx0 or sy1 <= sy0:
                continue
            part = layer.crop((sx0, sy0, sx1, sy1))
            patch.alpha_composite(part, (px + sx0, py + sy0))
        return patch, (self.bbox[0], self.bbox[1])


# ----------------------------------------------------------------------------
# the hand
# ----------------------------------------------------------------------------
class Hand:
    """The marker hand, nib at (0,0) in the image, drawn at a chosen scale.

    The nib is the image origin; the visible hand extends down-right. A soft
    shadow is pre-rendered so the hand reads as floating above the page.
    """

    def __init__(self, scale=0.62):
        path = ASSETS / "hand" / "hand.png"
        if not path.exists():
            build_hand_png(path)
        img = Image.open(path).convert("RGBA")
        # hand.svg has viewBox="-20 -20 420 420" rendered at 2x, so the nib at
        # (0,0) sits 40 px in from the top-left corner of the PNG.
        self.pad = 40
        self.img = img
        self.scale = scale
        shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
        alpha = img.split()[-1].filter(ImageFilter.GaussianBlur(7))
        shadow.putalpha(alpha.point(lambda a: int(a * 0.22)))
        self.shadow = shadow

    def draw(self, page, nib_xy, scale=None, alpha=255):
        s = (scale or self.scale) * page_scale(page)
        w = max(2, int(self.img.width * s))
        h = max(2, int(self.img.height * s))
        img = self.img.resize((w, h), Image.LANCZOS)
        sh = self.shadow.resize((w, h), Image.LANCZOS)
        if alpha < 255:
            img.putalpha(img.split()[-1].point(lambda a: a * alpha // 255))
            sh.putalpha(sh.split()[-1].point(lambda a: a * alpha // 255))
        # nib after resize sits at pad * s from the top-left
        x = int(round(nib_xy[0] - self.pad * s))
        y = int(round(nib_xy[1] - self.pad * s))
        page.alpha_composite(sh, (x, y))
        page.alpha_composite(img, (x, y))
        return page


# page_scale is set by the renderer so the hand sizes with the board, not the
# camera, which keeps it feeling like a real hand over paper.
_PAGE_SCALE = [1.0]


def page_scale(page=None):
    return _PAGE_SCALE[0]


def set_page_scale(s):
    _PAGE_SCALE[0] = s


def build_hand_png(out_path):
    """Rasterise assets/hand/hand.svg to a PNG through resvg if available."""
    svg = (ASSETS / "hand" / "hand.svg").read_text(encoding="utf-8")
    try:
        from resvg_py import svg_to_bytes  # type: ignore

        png = svg_to_bytes(svg_string=svg)
        Path(out_path).write_bytes(png)
        return
    except Exception:
        pass
    script = ASSETS / "hand" / "render_hand.mjs"
    proc = subprocess.run(["node", str(script), str(out_path)], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("cannot rasterise the hand: install resvg or node + @resvg/resvg-js")
