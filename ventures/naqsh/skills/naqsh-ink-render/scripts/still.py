"""Render a quick still of one shaped word with the ink reveal.

    python3 still.py "العلم نور" out.png [--letter 0.5] [--size 96]

Useful for tuning the nib and checking Arabic shaping before a full scene:
`--progress` (0..1 over all strokes) shows the word half-written, exactly as
the video renderer does.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw

import naqsh_core as core
from naqsh_core import Hand

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("text")
    ap.add_argument("out")
    ap.add_argument("--font", default=str((HERE.parents[2] / "studio" / "fonts" / "ArefRuqaa-Regular.ttf").resolve()))
    ap.add_argument("--size", type=float, default=96)
    ap.add_argument("--progress", type=float, default=0.55)
    ap.add_argument("--hand", default="on", choices=["on", "off"])
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--height", type=int, default=240)
    args = ap.parse_args()

    W, H = args.width, args.height
    page = Image.new("RGBA", (W, H), (250, 248, 243, 255))
    pt = core.PenText.build(args.text, args.font, args.size, origin=(60, H * 0.62))
    art = core.InkArt(pt, color=(31, 39, 43))

    # reveal strokes up to `progress` of total ink length
    total = sum(s.length for s in pt.strokes)
    remaining = total * args.progress
    progress = []
    for st in pt.strokes:
        if remaining <= 0:
            break
        p = min(1.0, remaining / st.length) if st.length else 1.0
        progress.append((st, p))
        remaining -= st.length
    rgba, origin = art.visible(progress)
    page.alpha_composite(rgba, (int(origin[0]), int(origin[1])))

    if args.hand == "on" and progress:
        st, p = progress[-1]
        end = st.points[int(math.floor(p * (len(st.points) - 1)))]
        core.set_page_scale(1.0)
        Hand(scale=0.5).draw(page, end)

    d = ImageDraw.Draw(page)
    d.text((60, 20), f"{args.text}  |  progress {args.progress:.0%}  |  {pt.width:.0f}px wide", fill=(120, 128, 134))
    page.convert("RGB").save(args.out)
    print(f"saved {args.out}: {len(pt.strokes)} strokes, {pt.width:.1f}px, "
          f"tracer={pt.tracer}, letters={len(set(s.letter for s in pt.strokes))}")


if __name__ == "__main__":
    main()
