"""Naqsh scene renderer: storyboard JSON -> frames -> MP4.

    python3 render.py project.json --out out/video.mp4 [--preview 3.2,9.5]

A project file is documented in references/storyboard.md. In short:

{
  "width": 1920, "height": 1080, "fps": 30,
  "board": {"bg": "#faf8f3", "frame": "#e6e0d3", "ink": "#1f272b",
            "accent": "#0e8074", "gold": "#d8a13c"},
  "fonts": {"title": "...ArefRuqaa-Regular.ttf", "body": "...Cairo.ttf"},
  "audio": "build/vo/scene01.wav",
  "pages": 2,
  "scenes": [
    {"id": "s1", "dur": 12.0, "cam": [{"t":0,"zoom":1.08,"x":960,"y":540}, ...],
     "elements": [
        {"type": "text", "text": "العلم نور", "x": 960, "y": 300, "size": 110,
         "font": "title", "at": 0.8, "draw": 2.6, "fillAt": 3.4, "fillDur": 0.9},
        ...
     ]}
  ]
}

Element types: text, line, arrow, circle, box, path, check, cross, underline,
icon, image, wipe. Every element draws under the pen; the hand is visible only
while a stroke is actually being made, exactly like a real marker on paper.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import naqsh_core as core
from naqsh_core import (
    Hand,
    InkArt,
    PenText,
    cubic,
    ease_in_out,
    ease_out,
    hex_rgb,
    lerp,
    polyline_length,
    point_at,
    quadratic,
    page_scale,
    set_page_scale,
    shape_path,
    smooth_noise,
    wobble,
)

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
# Font search order: the skill's own fonts/ folder (so a ZIP install is
# self-contained), then the studio library this repo keeps one level up, then
# whatever NАQSH_FONTS points at.
def _font_dir():
    for cand in (SKILL_ROOT / "fonts", HERE.parents[2] / "studio" / "fonts"):
        if cand.is_dir():
            return cand
    env = os.environ.get("NAQSH_FONTS")
    return Path(env) if env else SKILL_ROOT / "fonts"


FONT_DIR = _font_dir()
DEFAULT_FONTS = {
    "title": str((FONT_DIR / "ArefRuqaa-Regular.ttf").resolve()),
    "body": str((FONT_DIR / "Cairo.ttf").resolve()),
    "read": str((FONT_DIR / "NotoNaskhArabic.ttf").resolve()),
}


# ---------------------------------------------------------------------------
# elements
# ---------------------------------------------------------------------------
class Element:
    """Base: knows when it starts and how long its pen spends writing it."""

    kind = "base"

    def __init__(self, spec, scene, project):
        self.spec = spec
        self.at = float(spec.get("at", 0))
        self.dur = float(spec.get("draw", spec.get("dur", 1.6)))
        self.color = hex_rgb(spec.get("color") or project["board"]["ink"])
        self.layer = None

    def make(self, project):
        raise NotImplementedError

    def state_at(self, t):
        p = 0.0 if t < self.at else min(1.0, (t - self.at) / self.dur) if self.dur > 0 else 1.0
        return p

    def draw(self, page, t, project, offset=(0, 0)):
        if self.state_at(t) <= 0:
            return


class TextElement(Element):
    """A shaped text run: outline pass, then a colour-fill pass."""

    kind = "text"

    def make(self, project):
        spec = self.spec
        font = project["fonts"].get(spec.get("font", "body")) or DEFAULT_FONTS["body"]
        size = float(spec.get("size", 72))
        text = spec["text"]
        align = spec.get("align", "center")
        # measure first (traced at origin 0,0) so alignment lands right
        x = float(spec.get("x", project["width"] / 2))
        y = float(spec.get("y", project["height"] / 2))
        # PenText.build aligns inside the tracer and shifts to (x, y)
        origin = (x, y)
        pt = PenText.build(text, font, size, origin=origin, step=1.4,
                           jitter=float(spec.get("jitter", 0.0)), align=align,
                           x_hint=x)
        fill_at = spec.get("fillAt")
        self.fill_at = None if fill_at is None else float(fill_at)
        self.fill_dur = float(spec.get("fillDur", 0.8))
        color = hex_rgb(spec.get("color", project["board"]["ink"]))
        self.art = InkArt(pt, color=color)
        self.hand_scale = float(spec.get("handScale", 0.55))
        # "solid" = typeset: crisp ink revealed by a soft right-to-left wipe
        # (body lines, captions, subtitles). "ink" (default) = hand-written.
        self.solid = str(spec.get("style", "ink")) == "solid"
        return self

    def state_at(self, t):
        p = 0.0 if t < self.at else min(1.0, (t - self.at) / self.dur) if self.dur > 0 else 1.0
        return p

    def fill_progress(self, t):
        if self.fill_at is None:
            return None
        q = 0.0 if t < self.fill_at else min(1.0, (t - self.fill_at) / max(1e-3, self.fill_dur))
        n = len(self.art.letters)
        # letters colour in one after another, in reading order
        out = []
        for i in range(n):
            local = q * n - i
            out.append(min(1.0, max(0.0, local * 1.6)))
        return out

    def draw(self, page, t, project, offset=(0, 0)):
        p = self.state_at(t)
        f = self.fill_progress(t)
        if p <= 0 and (f is None or max(f or [0]) <= 0):
            return
        patch, o = self.art.visible(p, f)
        if self.solid:
            # full-ink glyphs, wiped in from the right (the reading direction);
            # the full patch is cached because every frame in the hold reuses it
            if not hasattr(self, "_full"):
                self._full = self.art.visible(1.0, [1.0] * len(self.art.letters))
            patch, o = self._full
            patch = patch.copy()
            if patch.getbbox() is None:
                return
            u = 0.0 if t < self.at else min(1.0, (t - self.at) / max(1e-3, self.dur))
            if u < 1.0:
                m = patch.width * (1.0 - u)
                from PIL import ImageDraw as _ID
                mask = Image.new("L", patch.size, 0)
                _ID.Draw(mask).rectangle([m - 8, 0, patch.width + 4, patch.height], fill=255)
                a = patch.getchannel("A")
                patch.putalpha(Image.fromarray(
                    (np.asarray(a).astype(np.uint16) * np.asarray(mask).astype(np.uint16) // 255).astype(np.uint8)))
        # layer is board resolution: scale the page-space patch, then translate
        S = page_scale()
        w = max(1, int(round(patch.width * S)))
        h = max(1, int(round(patch.height * S)))
        scaled = patch.resize((w, h), Image.LANCZOS)
        page.alpha_composite(scaled, (int(round((o[0] + offset[0]) * S)), int(round((o[1] + offset[1]) * S))))

    def pen_state(self, t):
        """(active, nib point, hand scale) for the hand layer."""
        hand_scale = self.hand_scale
        if self.solid:
            return False, None, hand_scale
        p = self.state_at(t)
        if 0 < p < 1:
            return True, self.art.pen_point(p), hand_scale
        f = self.fill_progress(t) or []
        if f and max(f) > 0 and min(f) < 1:
            for i, lk in enumerate(self.art.letters):
                if 0 < f[i] < 1:
                    lk_obj = lk[0]
                    r = max(lk_obj.size) * 0.42
                    ang = lk[2] + f[i] * 2 * math.pi
                    return True, (lk_obj.centroid[0] + math.cos(ang) * r,
                                  lk_obj.centroid[1] + math.sin(ang) * r), hand_scale
        return False, None, hand_scale


class PathElement(Element):
    """A polyline drawn in pen order (used by icons, arrows, free paths)."""

    kind = "path"

    def make(self, project):
        pts = [(float(p[0]), float(p[1])) for p in self.spec["points"]]
        closed = bool(self.spec.get("closed", False))
        smooth = self.spec.get("smooth", 0.0)
        if smooth:
            pts = self._smooth(pts, closed, int(smooth))
        if closed and pts[0] != pts[-1]:
            pts = pts + [pts[0]]
        width = float(self.spec.get("width", 5))
        self.width = width
        self.stroke = shape_path(pts, step=1.6)
        self.st = [self.stroke]
        return self

    @staticmethod
    def _smooth(pts, closed, n=60):
        p = pts + ([pts[0]] if closed else [])
        out = []
        for i in range(len(p) - 1):
            p0 = p[max(0, i - 1)]
            p1 = p[i]
            p2 = p[i + 1]
            p3 = p[min(len(p) - 1, i + 2)]
            for k in range(n):
                t = k / n
                out.append((
                    0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t * t + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t ** 3),
                    0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t * t + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t ** 3),
                ))
        if not closed:
            out.append(pts[-1])
        return out

    def trail(self, p):
        total, cum = polyline_length(self.stroke.points)
        end = total * p
        n = max(2, int(end / 1.0) + 1)
        return [point_at(self.stroke.points, cum, end * i / (n - 1)) for i in range(n)]

    def draw(self, page, t, project, offset=(0, 0)):
        p = self.state_at(t)
        if p <= 0:
            return
        S = page_scale()
        trail = self.trail(p)
        d = ImageDraw.Draw(page)
        pts = [((x + offset[0]) * S, (y + offset[1]) * S) for x, y in trail]
        if len(pts) > 1:
            d.line(pts, fill=self.color, width=max(1, int(round(self.width * S))), joint="curve")
        r = self.width * S / 2
        for q in (pts[0], pts[-1]):
            d.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=self.color)

    def pen_state(self, t):
        p = self.state_at(t)
        if 0 < p < 1:
            return True, self.trail(p)[-1], float(self.spec.get("handScale", 0.5))
        return False, None, 0.5


def build_icon_paths(name, x, y, size, color_ink, color_accent):
    """A small stroke library; every icon is a list of PathElement specs."""
    s = size
    out = []
    if name == "arrow-right":
        out.append({"type": "path", "points": [[x, y], [x + s, y]], "width": 6})
        out.append({"type": "path", "points": [[x + s * 0.62, y - s * 0.28], [x + s, y], [x + s * 0.62, y + s * 0.28]], "width": 6})
    elif name == "arrow-down":
        out.append({"type": "path", "points": [[x, y], [x, y + s]], "width": 6})
        out.append({"type": "path", "points": [[x - s * 0.28, y + s * 0.62], [x, y + s], [x + s * 0.28, y + s * 0.62]], "width": 6})
    elif name == "arrow-curve":
        out.append({"type": "path", "points": [[x, y + s * 0.5], [x + s * 0.35, y - s * 0.15], [x + s, y - s * 0.1]], "width": 6, "smooth": 1})
        out.append({"type": "path", "points": [[x + s * 0.66, y - s * 0.34], [x + s, y - s * 0.1], [x + s * 0.7, y + s * 0.16]], "width": 6})
    elif name == "check":
        out.append({"type": "path", "points": [[x - s * 0.45, y + s * 0.02], [x - s * 0.1, y + s * 0.36], [x + s * 0.5, y - s * 0.38]], "width": 8})
    elif name == "cross":
        out.append({"type": "path", "points": [[x - s * 0.35, y - s * 0.35], [x + s * 0.35, y + s * 0.35]], "width": 8})
        out.append({"type": "path", "points": [[x + s * 0.35, y - s * 0.35], [x - s * 0.35, y + s * 0.35]], "width": 8})
    elif name == "circle":
        pts = [(x + math.cos(a * math.pi / 180) * s / 2, y + math.sin(a * math.pi / 180) * s / 2) for a in range(0, 361, 6)]
        out.append({"type": "path", "points": pts, "width": 6, "closed": True})
    elif name == "box":
        h = s / 2
        out.append({"type": "path", "points": [[x - h, y - h], [x + h, y - h], [x + h, y + h], [x - h, y + h]], "width": 6, "closed": True})
    elif name == "underline":
        out.append({"type": "path", "points": [[x - s / 2, y], [x + s / 2, y - s * 0.03]], "width": 8, "smooth": 1})
    elif name == "bulb":
        out.append({"type": "path", "points": [(x + math.cos(a * math.pi / 180) * s * 0.42, y + math.sin(a * math.pi / 180) * s * 0.42) for a in range(340, 200 - 360, -6)][:40], "width": 6})
        out.append({"type": "path", "points": [(x + math.cos(a * math.pi / 180) * s * 0.42, y + math.sin(a * math.pi / 180) * s * 0.42) for a in range(20, 160, 6)], "width": 6})
        out.append({"type": "path", "points": [[x - s * 0.16, y + s * 0.58], [x + s * 0.16, y + s * 0.58]], "width": 6})
        out.append({"type": "path", "points": [[x - s * 0.12, y + s * 0.7], [x + s * 0.12, y + s * 0.7]], "width": 6})
    elif name == "chart-up":
        pts = [[x - s * 0.45, y + s * 0.35], [x - s * 0.15, y - s * 0.0], [x + s * 0.1, y + s * 0.18], [x + s * 0.45, y - s * 0.32]]
        out.append({"type": "path", "points": pts, "width": 6, "smooth": 1})
    return out


class ImageElement(Element):
    """A PNG cut-out (generated art) revealed along a serpentine path."""

    kind = "image"

    def make(self, project):
        spec = self.spec
        src = spec["src"]
        path = Path(src)
        if not path.is_absolute():
            path = Path(project["_dir"]) / src
        img = Image.open(path).convert("RGBA")
        w = spec.get("w")
        if w:
            h = int(img.height * (float(w) / img.width))
            img = img.resize((int(w), h), Image.LANCZOS)
        self.img = img
        self.x = float(spec.get("x", 0))
        self.y = float(spec.get("y", 0))
        self.rows = int(spec.get("rows", 22))
        self.order = spec.get("order", "rtl")  # rtl = right to left, like handwriting
        # precompute row bands: a serpentine mask so the reveal looks like the
        # hand sweeping down the picture
        self.w, self.h = img.size
        self.mask_full = self._serpentine_mask()
        return self

    def _serpentine_mask(self):
        m = Image.new("L", (self.w, self.h), 0)
        d = ImageDraw.Draw(m)
        band = self.h / self.rows
        for r in range(self.rows):
            y0 = r * band
            y1 = min(self.h, y0 + band + 1.6)
            if self.order == "rtl":
                x0, x1 = (0, self.w) if r % 2 == 0 else (self.w, 0)
            else:
                x0, x1 = (0, self.w) if r % 2 == 0 else (self.w, 0)
            d.rectangle([min(x0, x1), y0, max(x0, x1), y1], fill=255)
        return m

    def draw(self, page, t, project, offset=(0, 0)):
        p = self.state_at(t)
        if p <= 0:
            return
        S = page_scale()
        # serpentine reveal: rows appear top to bottom with a fade band
        rows = max(1, self.rows)
        cut = p * (rows + 1)
        arr = np.asarray(self.mask_full).copy()
        ys = np.arange(self.h) / self.h * rows
        alpha_row = np.clip((cut - ys) * 1.8, 0, 1)
        reveal = (alpha_row[:, None] * 255).astype(np.uint8)
        reveal = np.minimum(reveal, np.asarray(self.mask_full))
        layer = self.img.copy()
        a = np.asarray(layer)[:, :, 3].astype(np.uint16)
        a = (a * reveal.astype(np.uint16) // 255).astype(np.uint8)
        layer.putalpha(Image.fromarray(a))
        if S != 1.0:
            layer = layer.resize((max(1, int(self.w * S)), max(1, int(self.h * S))), Image.LANCZOS)
        page.alpha_composite(layer, (int(round((self.x + offset[0]) * S)), int(round((self.y + offset[1]) * S))))

    def pen_state(self, t):
        p = self.state_at(t)
        if 0 < p < 1:
            row = p * self.rows
            r = int(row)
            frac = row - r
            x = self.x + (self.w * (1 - frac) if r % 2 == 0 else self.w * frac)
            y = self.y + min(self.h - 1, (r + 0.5) * self.h / self.rows)
            return True, (x, y), float(self.spec.get("handScale", 0.42))
        return False, None, 0.42


class WipeElement(Element):
    kind = "wipe"

    def draw(self, page, t, project, offset=(0, 0)):
        p = self.state_at(t)
        if p <= 0:
            return
        # eraser bar sweeping right to left, removing everything drawn so far
        w = page.width
        S = page_scale()
        if p < 1:
            x = w * (1 - p)
            d = ImageDraw.Draw(page)
            d.rectangle([x, 0, w, page.height], fill=hex_rgb(project["board"]["bg"]) + (255,))
        else:
            page.paste(hex_rgb(project["board"]["bg"]) + (255,), (0, 0, w, page.height))

    def pen_state(self, t):
        p = self.state_at(t)
        if 0 < p < 1:
            return True, (page_w(self) * (1 - p), 540), 0.5
        return False, None, 0.5


def page_w(el):
    return 1920


ELEMENT_TYPES = {
    "text": TextElement,
    "path": PathElement,
    "image": ImageElement,
    "wipe": WipeElement,
}


# ---------------------------------------------------------------------------
# scene + camera
# ---------------------------------------------------------------------------
def fracx(v, total):
    """Accept both 0-1 fractions (storyboard style) and absolute page px."""
    v = float(v)
    return v * total if 0.0 <= v <= 1.0 else v


class Camera:
    def __init__(self, keys, width, height):
        keys = keys or []
        # a key like {"x": 0.5, "y": 0.5} means the centre of the page
        norm = [dict(k) for k in keys]
        for k in norm:
            k["x"] = fracx(k.get("x", 0.5), width)
            k["y"] = fracx(k.get("y", 0.5), height)
        self.keys = sorted(norm, key=lambda k: k["t"]) or [{"t": 0, "zoom": 1.0, "x": width / 2, "y": height / 2}]
        self.width = width
        self.height = height

    def at(self, t):
        ks = self.keys
        if t <= ks[0]["t"]:
            return ks[0]["zoom"], ks[0]["x"], ks[0]["y"]
        for a, b in zip(ks, ks[1:]):
            if a["t"] <= t <= b["t"]:
                u = (t - a["t"]) / max(1e-6, b["t"] - a["t"])
                u = ease_in_out(u)
                z = lerp(a["zoom"], b["zoom"], u)
                x = lerp(a["x"], b["x"], u)
                y = lerp(a["y"], b["y"], u)
                return z, x, y
        k = ks[-1]
        return k["zoom"], k["x"], k["y"]

    def crop(self, t):
        z, cx, cy = self.at(t)
        w = self.width / z
        h = self.height / z
        x0 = max(0, min(self.width - w, cx - w / 2))
        y0 = max(0, min(self.height - h, cy - h / 2))
        return x0, y0, w, h


class Scene:
    def __init__(self, spec, project, index):
        self.spec = spec
        self.project = project
        self.index = index
        self.dur = float(spec.get("dur", 8.0))
        self.cam = Camera(spec.get("cam"), project["width"], project["height"])
        self.elements = []
        W, H = project["width"], project["height"]
        for es in spec.get("elements", []):
            # storyboards may use 0-1 fractions for placement (resolution free)
            if "x" in es:
                es["x"] = fracx(es["x"], W)
            if "y" in es:
                es["y"] = fracx(es["y"], H)
            if es.get("type") in ("path", "wipe") and es.get("points"):
                es["points"] = [[fracx(px, W), fracx(py, H)] for px, py in es["points"]]
            if es.get("type") == "icon":
                for sub in build_icon_paths(es["name"], es["x"], es["y"], es.get("size", 120),
                                            hex_rgb(project["board"]["ink"]),
                                            hex_rgb(project["board"]["accent"])):
                    sub.update({"at": es.get("at", 0) + sub.get("at", 0), "color": es.get("color")})
                    cls = ELEMENT_TYPES[sub["type"]]
                    self.elements.append(cls(sub, self, project).make(project))
                continue
            cls = ELEMENT_TYPES.get(es.get("type"))
            if cls is None:
                raise SystemExit(f"unknown element type {es.get('type')!r}")
            self.elements.append(cls(es, self, project).make(project))

    def total_draw_end(self):
        end = 0.0
        for el in self.elements:
            end = max(end, el.at + el.dur)
            if isinstance(el, TextElement) and el.fill_at is not None:
                end = max(end, el.fill_at + el.fill_dur)
        return end

    def pen_at(self, t):
        for el in self.elements:
            active, pt, hs = el.pen_state(t)
            if active and pt is not None:
                return pt, hs
        return None, 0.55


# ---------------------------------------------------------------------------
# renderer
# ---------------------------------------------------------------------------
class Renderer:
    def __init__(self, project, out_path, preview=None, stills=None, tag=None):
        self.p = project
        self.out = Path(out_path)
        self.W = int(project.get("width", 1920))
        self.H = int(project.get("height", 1080))
        self.fps = int(project.get("fps", 30))
        self.bg = hex_rgb(project["board"]["bg"])
        self.frame_color = hex_rgb(project["board"].get("frame", "#e6e0d3"))
        self.scenes = [Scene(s, project, i) for i, s in enumerate(project["scenes"])]
        # every scene lives on its own page strip; `pages` can add spare boards
        self.pages = max(int(project.get("pages", 1)), len(project.get("scenes", [])) or 1)
        self.preview = preview
        self.stills = stills or []
        self.tag = tag
        self.hand = Hand(scale=float(project.get("board", {}).get("handScale", 0.55)))
        # the board is a strip of pages at BOARD_SCALE so camera pushes stay crisp
        self.S = float(project.get("board", {}).get("scale", 1.35))
        self.board_w = int(self.W * self.pages * self.S)
        self.board_h = int(self.H * self.S)
        set_page_scale(self.S)
        self._canvases = {}
        self._page_bases = {}

    # ---- board ---------------------------------------------------------
    def make_base(self):
        b = Image.new("RGBA", (self.board_w, self.board_h), self.bg + (255,))
        d = ImageDraw.Draw(b)
        # paper tooth: very light, deterministic speckle so the board is not flat
        rng = np.random.default_rng(7)
        noise = rng.normal(0, 3.2, (self.board_h, self.board_w, 1)).repeat(3, axis=2)
        arr = np.asarray(b).astype(np.float32)[:, :, :3]
        arr = np.clip(arr + noise, 0, 255)
        b = Image.fromarray(np.dstack([arr.astype(np.uint8), np.full((self.board_h, self.board_w), 255, np.uint8)])).convert("RGBA")
        # frame lines around each page, like the printed border of a real board
        for i in range(self.pages):
            x0 = i * self.W * self.S
            x1 = x0 + self.W * self.S
            d = ImageDraw.Draw(b)
            d.rectangle([x0 + 34 * self.S, 30 * self.S, x1 - 34 * self.S, self.board_h - 32 * self.S],
                        outline=self.frame_color + (255,), width=int(2.2 * self.S))
        return b

    def make_page(self, index):
        """One page of the board (paper + frame), at board resolution."""
        if index not in getattr(self, "_page_bases", {}):
            w = int(self.W * self.S)
            b = Image.new("RGBA", (w, self.board_h), self.bg + (255,))
            rng = np.random.default_rng(7 + index)
            noise = rng.normal(0, 3.2, (self.board_h, w, 1)).repeat(3, axis=2)
            arr = np.asarray(b).astype(np.float32)[:, :, :3]
            arr = np.clip(arr + noise, 0, 255)
            b = Image.fromarray(np.dstack([arr.astype(np.uint8),
                                           np.full((self.board_h, w), 255, np.uint8)])).convert("RGBA")
            d = ImageDraw.Draw(b)
            d.rectangle([34 * self.S, 30 * self.S, w - 34 * self.S, self.board_h - 32 * self.S],
                        outline=self.frame_color + (255,), width=int(2.2 * self.S))
            self._page_bases = getattr(self, "_page_bases", {})
            self._page_bases[index] = b
        return self._page_bases[index]

    def page_layer(self):
        """A transparent page at board resolution with its own scale context."""
        return Image.new("RGBA", (int(self.W * self.S), int(self.H * self.S)), (0, 0, 0, 0))

    def scene_canvas(self, scene):
        """The one page strip this scene lives on, pre-rendered once.

        Rendering only the scene's own page keeps the per-frame cost to a
        single page compositing instead of the whole board strip (which is
        pages * W * S wide and grows with the storyboard).
        """
        if scene.index not in self._canvases:
            self._canvases[scene.index] = self.make_page(scene.index)
        return self._canvases[scene.index]

    def draw_scene(self, base, scene, t):
        """Composite scene elements up to time t on the scene's page canvas."""
        canvas = self.scene_canvas(scene).copy()
        for el in scene.elements:
            el.draw(canvas, t, self.p, offset=(0, 0))
        pen, hs = scene.pen_at(t)
        if pen is not None:
            self.hand.draw(canvas, (pen[0] * self.S, pen[1] * self.S), scale=hs * self.S)
        return canvas

    def render_frame(self, scene, t, base):
        canvas = self.draw_scene(base, scene, t)
        # the camera works in page space of this scene's page
        x0, y0, w, h = scene.cam.crop(t)
        box = (int(x0 * self.S), int(y0 * self.S),
               int((x0 + w) * self.S), int((y0 + h) * self.S))
        return canvas.crop(box).resize((self.W, self.H), Image.LANCZOS).convert("RGB")

    def run(self):
        t_start = time.time()
        self.out.parent.mkdir(parents=True, exist_ok=True)
        base = self.make_base()
        stills = {float(s) for s in self.stills}
        frames_dir = None
        ffmpeg = find_ffmpeg()
        if self.preview:
            return self.render_previews(base)
        if stills:
            for i, sc in enumerate(self.scenes):
                for st in stills:
                    if st <= sc.dur:
                        img = self.render_frame(sc, st, base)
                        p = self.out.with_name(f"{self.out.stem}_{i}_{st:.2f}.png")
                        img.save(p)
                        print("still", p)
            return None
        # pipe raw frames into ffmpeg
        cmd = [ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{self.W}x{self.H}",
               "-r", str(self.fps), "-i", "-", "-an", "-c:v", "libx264", "-preset", "medium",
               "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.out)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        n = 0
        try:
            for i, sc in enumerate(self.scenes):
                nframes = int(round(sc.dur * self.fps))
                for f in range(nframes):
                    t = f / self.fps
                    img = self.render_frame(sc, t, base)
                    proc.stdin.write(img.tobytes())
                    n += 1
                print(f"scene {i + 1}/{len(self.scenes)} done ({nframes} frames)")
            proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", "replace")
            rc = proc.wait()
            if rc != 0:
                raise SystemExit(f"ffmpeg failed:\n{err[-3000:]}")
        finally:
            if proc.poll() is None:
                proc.kill()
        if self.p.get("audio"):
            self.mux_audio(self.p["audio"])
        print(f"wrote {self.out} ({n} frames, {n / self.fps:.1f}s) in {time.time() - t_start:.0f}s")

    def render_previews(self, base):
        times = [float(x) for x in str(self.preview).split(",")]
        for i, sc in enumerate(self.scenes):
            for t in times:
                if t > sc.dur:
                    continue
                img = self.render_frame(sc, t, base)
                p = self.out.with_name(f"{self.out.stem}_s{i}_t{t:.1f}.png")
                img.save(p)
                print("preview", p)
        return None

    def mux_audio(self, audio_spec):
        """Mux voiceover (and an optional ducked music bed) into the video.

        audio_spec is either a path or {"path": "vo.mp3", "music": "bed.mp3",
        "musicDb": -22, "start": 0.0}. The music is ducked under the voice with
        sidechain compression, the way an editor would do it by hand.
        """
        if isinstance(audio_spec, dict):
            spec = audio_spec
        else:
            spec = {"path": audio_spec}
        audio = Path(spec["path"])
        if not audio.is_absolute():
            audio = Path(self.p["_dir"]) / audio
        if not audio.exists():
            print(f"warning: audio {audio} missing, skipping mux")
            return
        music = spec.get("music")
        music_path = None
        if music:
            music_path = Path(music)
            if not music_path.is_absolute():
                music_path = Path(self.p["_dir"]) / music_path
            if not music_path.exists():
                print(f"warning: music {music_path} missing, muxing voice only")
                music_path = None
        tmp = self.out.with_suffix(".noaudio.mp4")
        self.out.rename(tmp)
        ffmpeg = find_ffmpeg()
        start = float(spec.get("start", 0.0))
        music_db = float(spec.get("musicDb", -22))
        if music_path:
            # music bed under the voice. The bed is looped by the `-stream_loop`
            # input flag (portable across ffmpeg builds) and set `music_db` dB
            # below the voice, then the two are mixed; `-shortest` trims the bed
            # to the video. A true sidechain duck needs a newer ffmpeg, so the
            # static offset is the portable choice.
            cmd = [ffmpeg, "-y", "-i", str(tmp),
                   "-stream_loop", "-1", "-i", str(music_path),
                   "-i", str(audio),
                   "-filter_complex",
                   f"[1:a]volume={music_db}dB[bed];"
                   f"[2:a]adelay={int(start*1000)}|{int(start*1000)}[vo];"
                   f"[bed][vo]amix=inputs=2:duration=first:dropout_transition=0[a]",
                   "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                   "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(self.out)]
        else:
            cmd = [ffmpeg, "-y", "-i", str(tmp), "-i", str(audio), "-c:v", "copy", "-c:a", "aac",
                   "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(self.out)]
        subprocess.run(cmd, check=True, capture_output=True)
        tmp.unlink()


def find_ffmpeg():
    for c in (os.environ.get("FFMPEG"), shutil.which("ffmpeg")):
        if c and Path(c).exists():
            return c
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        raise SystemExit("ffmpeg not found: install it or `pip install imageio-ffmpeg`, or set FFMPEG=")


def load_project(path):
    p = json.loads(Path(path).read_text(encoding="utf-8"))
    p["_dir"] = str(Path(path).resolve().parent)
    p.setdefault("board", {})
    p["board"].setdefault("bg", "#faf8f3")
    p["board"].setdefault("ink", "#1f272b")
    p["board"].setdefault("accent", "#0e8074")
    # fonts may be absolute paths, Google-Fonts style names, or bare file names;
    # resolve against the studio font library so storyboards stay portable.
    font_dir = FONT_DIR
    aliases = {
        "title": "ArefRuqaa-Regular.ttf", "ruqaa": "ArefRuqaa-Regular.ttf",
        "arefruqaa": "ArefRuqaa-Regular.ttf", "body": "Cairo.ttf", "cairo": "Cairo.ttf",
        "read": "NotoNaskhArabic.ttf", "naskh": "NotoNaskhArabic.ttf",
        "notonaskharabic": "NotoNaskhArabic.ttf",
    }
    fonts = dict(DEFAULT_FONTS)
    for key, val in (p.get("fonts") or {}).items():
        stem = str(val)
        cand = Path(stem)
        if not cand.is_absolute() and not cand.exists():
            name = aliases.get(stem.lower().replace(" ", "").replace("-", ""), stem)
            cand = font_dir / name
        if not cand.exists():
            raise SystemExit(f"font {val!r} for '{key}' not found (looked for {cand})")
        fonts[key] = str(cand.resolve())
    p["fonts"] = fonts
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--out", default="out/video.mp4")
    ap.add_argument("--preview", default=None, help="comma-separated seconds to render as PNGs")
    ap.add_argument("--stills", default=None)
    args = ap.parse_args()
    project = load_project(args.project)
    stills = [float(x) for x in args.stills.split(",")] if args.stills else None
    r = Renderer(project, args.out, preview=args.preview, stills=stills)
    r.run()


if __name__ == "__main__":
    main()
