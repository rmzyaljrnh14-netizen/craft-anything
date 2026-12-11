---
name: naqsh-ink-render
description: Render Arabic whiteboard-animation videos from a JSON storyboard — real HarfBuzz-shaped Ruqaa/Naskh calligraphy drawn stroke by stroke under a marker hand, with camera pushes, hand-drawn icons and picture reveals. Use when asked to produce a whiteboard/explainer video, an animated Arabic title, or any "hand draws the idea" sequence.
license: MIT
compatibility: Python 3.10+ (Pillow, numpy, fonttools, uharfbuzz) and ffmpeg. No browser, no network, no API keys.
metadata:
  channel: naqsh
  language: ar
  output: 1920x1080 @ 30 fps MP4
---

# naqsh-ink-render

A local rendering engine for Arabic whiteboard animation. It is not a wrapper
around a video API: it traces glyph outlines with HarfBuzz, walks the pen along
those outlines, and rasterises each frame with Pillow. The result is authentic
Arabic calligraphy being written — not a font fading in.

## What it does

| Capability | How |
| --- | --- |
| Arabic text drawn stroke by stroke | HarfBuzz shaping → glyph outlines → pen path per letter, right to left |
| Ink look | outline band riding the nib, then a radial colour fill per letter |
| Marker hand glued to the nib | `assets/hand/hand.png`, nib at (0,0), scale per element |
| Body text / captions | `"style": "solid"` — crisp ink revealed in reading direction, no hand |
| Hand-drawn icons | `arrow-right/down/curve`, `check`, `cross`, `circle`, `box`, `underline`, `bulb`, `chart-up` |
| Picture reveals | `image` elements swept in along a serpentine path |
| Camera | keyframed zoom/pan in fractions of the page |
| Output | H.264 MP4 via ffmpeg, optional audio mux, `--stills` for review |

## Install

```bash
# inside the skill folder
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# ffmpeg: apt install ffmpeg  |  brew install ffmpeg  |  npm i @ffmpeg-installer/ffmpeg
export FFMPEG=/path/to/ffmpeg        # only needed if it is not on PATH
```

Fonts ship inside the skill (`fonts/`, all three OFL-licensed): `"title"` →
ArefRuqaa-Regular.ttf (Ruqaa calligraphy), `"body"` → Cairo.ttf, `"read"` →
NotoNaskhArabic.ttf. In this repo the renderer prefers the studio library at
`ventures/naqsh/studio/fonts/`; a ZIP install with no studio folder falls back
to the bundled `fonts/`. Any key may also be an absolute path, and
`NAQSH_FONTS` overrides the whole search.

The hand PNG is committed, so Node is optional. To regenerate it:
`npm i && npm run hand`.

## Run

```bash
cd scripts
python render.py ../examples/naqsh_intro.json --out /tmp/naqsh_intro.mp4
python render.py ../examples/naqsh_intro.json --stills 2,5,13.5   # review PNGs
python render.py ../examples/naqsh_intro.json --preview           # low-res fast pass
```

`--stills` writes `out_<scene>_<time>.png` next to the output and uses the same
frame path as the video, so what you inspect is what ships.

## Storyboard format

All geometry may be given as fractions of the page (0–1) or page pixels.

```json
{
  "width": 1920, "height": 1080, "fps": 30,
  "board": {"bg": "#f7f4ec", "frame": "#e4dccb", "ink": "#1b232a",
            "accent": "#d9532e", "scale": 1.25, "handScale": 0.42},
  "fonts": {"title": "title", "body": "body", "read": "read"},
  "scenes": [
    {"id": "open", "dur": 7.2,
     "cam": [{"t": 0, "zoom": 1.03, "x": 0.5, "y": 0.5},
             {"t": 7.2, "zoom": 1.0, "x": 0.5, "y": 0.49}],
     "elements": [
       {"type": "text", "text": "نقش", "x": 0.5, "y": 0.40, "size": 360,
        "font": "title", "align": "center",
        "at": 0.5, "draw": 2.6, "fillAt": 3.3, "fillDur": 0.9},
       {"type": "text", "text": "أفكارٌ تُرسم… لا تُقال", "x": 0.5, "y": 0.62,
        "size": 78, "font": "body", "style": "solid", "at": 4.6, "draw": 1.6},
       {"type": "icon", "name": "underline", "x": 0.5, "y": 0.68,
        "size": 300, "at": 6.35, "color": "#d9532e"}
     ]}
  ]
}
```

### Element reference

- **text** — `text, x, y, size, font, align(center|right|left), at, draw, fillAt,
  fillDur, color, jitter, handScale, style(ink|solid)`.
  `at`+`draw` is the handwriting pass; `fillAt`+`fillDur` the colour fill.
- **path** — `points[[x,y],…], width, smooth(0|1), closed, at, dur, color`.
- **icon** — `name, x, y, size, at, color` (strokes draw one after another).
- **image** — `src, w, x, y, at, rows, order(rtl|ltr)`; `src` is relative to the
  storyboard file.
- **wipe** — `x, y, w, h, direction, at, dur, color` for section wipes.

### Camera

`cam` keys use `t` in seconds, `zoom` ≥ 1, and `x`/`y` as the centre of interest
(0.5, 0.5 = page centre). Keys ease in/out and are clamped to the page. Keep
zoom changes small (1.0 → 1.06) — whiteboard videos read as drift when the
camera moves much.

## Craft rules that the engine assumes

1. One idea per scene, 3–5 elements, 6–10 s per scene.
2. Element starts ~0.5 s after the word that names it is spoken.
3. Draw, do not fade: every element has a pen path. Only captions use `solid`.
4. Icons 1–2 s, characters 3–5 s, diagrams 10–15 s.
5. A new stroke every ≤0.2 s of screen time; never leave the board static while
   the voiceover talks.
6. Black line + one accent. The accent marks the single most important word.
7. 60–90 s = 150–300 Arabic words. Arabic narration runs ~2.5 words/s.

## Verify your output

```bash
python render.py board.json --stills 1,3,6,9,14
```
Open the stills. Check: the nib sits on the ink, letters join correctly, no
element overflows the page, and the last frame of each scene is complete.
A text run with `letters` in the single digits for a multi-word line means the
shaping or the grouping is wrong — inspect `trace_text` output before shipping.

## Layout

```
naqsh-ink-render/
├── SKILL.md
├── requirements.txt
├── assets/hand/          hand.png (nib at 0,0), hand.svg, build_hand.mjs
├── fonts/                 ArefRuqaa, Cairo, NotoNaskhArabic + OFL licences
├── demo/naqsh_intro.mp4   40 s rendered sample (this exact engine)
├── examples/naqsh_intro.json + demo_storyboard.png
├── references/storyboard.md   schema details and timing recipes
└── scripts/
    ├── naqsh_core.py     PenText (HarfBuzz trace), LetterInk, InkArt, Hand
    ├── render.py         elements, camera, board, ffmpeg pipe
    ├── still.py          single-frame tester
    └── naqsh_engine/word_trace.py   shaping + outline flattening
```
