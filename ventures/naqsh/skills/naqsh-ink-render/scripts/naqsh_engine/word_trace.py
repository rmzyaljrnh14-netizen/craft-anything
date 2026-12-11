"""Word outline tracer: shapes Arabic with HarfBuzz and flattens glyph outlines.

    python3 word_trace.py plan.json out.json

plan.json:
  { "font": "/path/font.ttf", "text": "العلم", "size": 96, "originX": 0,
    "originY": 200, "direction": "rtl" }
out.json:
  { "width": 210.5, "letters": 5, "contours": [ [[x,y],...], ... ],
    "pen": {"width": 2.9, "spacing": 1.5}, "tracer": "harfbuzz" }

Shaping goes through uharfbuzz (the same engine browsers use), so joining
forms, ligatures (لا) and mark positioning (i'jam dots) are exact. Contours are
flattened glyph outlines in page space (Y down), used to measure the pen path.
Ink comes from the same outlines, clipped by the pen window, so these contours
are the single source of truth for both.

Requires: fonttools, uharfbuzz  (`pip install fonttools uharfbuzz`)
"""
from __future__ import annotations

import json
import sys

from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

try:
    import uharfbuzz as hb
except ImportError:  # pragma: no cover
    hb = None


class FlatPen(BasePen):
    """Records contours as flattened polylines in font units."""

    def __init__(self, gs, step=1.0):
        super().__init__(gs)
        self.step = step
        self.contours = []
        self.cur = None

    def _moveTo(self, pt):
        self.cur = [pt]
        self.contours.append(self.cur)

    def _lineTo(self, pt):
        if self.cur is None:
            self.cur = [pt]
            self.contours.append(self.cur)
            return
        self.cur.append(pt)

    def _curveToOne(self, a, b, c):
        p0 = self._getCurrentPoint()
        for i in range(1, 25):
            t = i / 24
            u = 1 - t
            px = u**3 * p0[0] + 3 * u * u * t * a[0] + 3 * u * t * t * b[0] + t**3 * c[0]
            py = u**3 * p0[1] + 3 * u * u * t * a[1] + 3 * u * t * t * b[1] + t**3 * c[1]
            self.cur.append((px, py))

    def _qCurveToOne(self, b, c):
        p0 = self._getCurrentPoint()
        for i in range(1, 21):
            t = i / 20
            u = 1 - t
            px = u * u * p0[0] + 2 * u * t * b[0] + t * t * c[0]
            py = u * u * p0[1] + 2 * u * t * b[1] + t * t * c[1]
            self.cur.append((px, py))

    def _closePath(self):
        if self.cur and len(self.cur) > 1 and self.cur[0] != self.cur[-1]:
            self.cur.append(self.cur[0])
        self.cur = None


def shape_harfbuzz(font_path, text, direction="rtl"):
    """Return glyphs in visual order: [(gid, xAdvance, xOffset, yOffset)]."""
    blob = hb.Blob.from_file_path(font_path)
    face = hb.Face(blob)
    font = hb.Font(face)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    if direction:
        buf.direction = direction
    hb.shape(font, buf, {"kern": True, "liga": True})
    out = []
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        out.append((info.codepoint, pos.x_advance, pos.x_offset, pos.y_offset, info.cluster))
    return out


def main():
    plan_p, out_p = sys.argv[1], sys.argv[2]
    with open(plan_p, encoding="utf-8") as fh:
        plan = json.load(fh)
    font_path = plan["font"]
    font = TTFont(font_path)
    upem = font["head"].unitsPerEm
    scale = plan["size"] / upem
    glyphset = font.getGlyphSet()
    order = font.getGlyphOrder()
    if hb is None:
        raise SystemExit("uharfbuzz is required for correct Arabic shaping: pip install uharfbuzz")

    glyphs = shape_harfbuzz(font_path, plan["text"], plan.get("direction", "rtl"))
    # HarfBuzz returns glyphs left-to-right for RTL text already (visual order).
    x = plan.get("originX", 0)
    y = plan.get("originY", 0)
    contours = []
    baseline_letters = []
    # base glyphs (adv>0) own the marks that sit on them; a mark glyph gets the
    # nearest base by x so dots/i'jam travel with their letter.
    bases = []      # [{x, adv, contours: []}]
    marks = []      # [{x, contours: []}]
    for gid, adv, xo, yo, cluster in glyphs:
        gname = order[gid]
        fp = FlatPen(glyphset)
        glyphset[gname].draw(fp)
        gx = x + xo * scale
        gy = y - yo * scale
        glyph_contours = []
        for c in fp.contours:
            pts = [(round(gx + px * scale, 2), round(gy - py * scale, 2)) for px, py in c]
            if len(pts) > 1:
                glyph_contours.append([list(p) for p in pts])
                contours.append([list(p) for p in pts])
        if adv > 0:
            bases.append({"x": gx, "adv": adv * scale, "contours": glyph_contours,
                          "cluster": cluster})
        elif glyph_contours:
            marks.append({"x": gx, "adv": 0, "contours": glyph_contours, "cluster": cluster})
        baseline_letters.append({"cluster": cluster, "x": round(gx, 2), "adv": round(adv * scale, 2),
                                 "glyph": gname, "base": adv > 0})
        x += adv * scale
    for m in marks:
        if not bases:
            bases.append(m)
            continue
        near = min(bases, key=lambda b: abs(b["x"] + b["adv"] / 2 - m["x"]))
        near["contours"].extend(m["contours"])
    width = x - plan.get("originX", 0)
    size = plan["size"]
    # Reading order for Arabic is right-to-left: the caller walks `groups`
    # from the last base to the first. Each group is one written letter with
    # its body and its i'jam dots together.
    out = {
        "width": round(width, 2),
        "letters": len(bases),
        "contours": contours,
        "groups": [
            {"x": round(b["x"], 2), "contours": b["contours"]} for b in bases
        ],
        "pen": {
            "width": round(max(2.4, size * 0.030), 2),
            "spacing": round(max(1.4, size * 0.011), 2),
        },
        "tracer": "harfbuzz",
        "glyphs": baseline_letters,
    }
    with open(out_p, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    print(json.dumps({"ok": True, "letters": len(bases), "contours": len(contours)}))


if __name__ == "__main__":
    main()
