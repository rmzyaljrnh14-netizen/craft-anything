# Storyboard reference

## Coordinates

Every geometry value may be written two ways:

- **fraction** — `0.0 … 1.0` of the page width/height. Preferred: the storyboard
  stays valid if you change 1920×1080 to 1080×1920.
- **page pixels** — any value outside 0–1 is taken as pixels.

`x` is the *anchor*: for `align: "center"` it is the centre of the run, for
`"right"` the right edge, for `"left"` the left edge. `y` is the baseline of the
first line; ArefRuqaa sits well above its baseline, so a title at `y: 0.40`
visually occupies roughly 0.25–0.40.

## Timing model

Each element has an independent timeline:

```
at ────────────────► at + draw      (pen travels the outline)
                              fillAt ► fillAt + fillDur   (colour fills)
```

- `draw` should equal `path length / pen speed`. A comfortable Arabic speed is
  380–520 page px/s; at `size: 90` a 400 px word takes ~1.0 s.
- Fill reads best at 50–60 % of the draw duration, starting ~0.6–0.9 s after
  the outline completes.
- `solid` text uses `at`/`draw` only: the ink is wiped in over `draw` seconds.

A scene's duration should be `max(element end) + 0.4 … 0.8 s` of breathing room.

## Recipes

### Title card (7 s)

```json
{"type":"text","text":"نقش","x":0.5,"y":0.40,"size":360,"font":"title",
 "align":"center","at":0.5,"draw":2.6,"fillAt":3.3,"fillDur":0.9},
{"type":"text","text":"أفكارٌ تُرسم… لا تُقال","x":0.5,"y":0.62,"size":78,
 "font":"body","style":"solid","at":4.6,"draw":1.6},
{"type":"icon","name":"underline","x":0.5,"y":0.68,"size":300,"at":6.35,
 "color":"#d9532e"}
```

### Concept with icon (8 s)

Icon first (the viewer sees the object), then the label, then an arrow tying
them together. Icon 1–2 s, text 1.5–2 s, arrow 0.8 s.

### Diagram build (12–15 s)

Start with the box or chart, then add labels inside, then arrows between. Never
place more than 3 arrows in one scene; draw them in the order the voiceover
mentions them.

### Chapter bump (3–4 s)

A single word in `title`, `draw` 1.4 s, `fillAt` +0.4, then hold. Cut on the
fill completion.

## Colour

The classic whiteboard palette is one ink and one accent:

| Role | Value |
| --- | --- |
| ink | `#1b232a` (never pure black — reads harsh on paper) |
| paper | `#f7f4ec` with `#e4dccb` frame |
| accent | `#d9532e` (orange-red, the single most important word) |
| second accent | `#c9962c` (mustard, arrows and highlights) |
| success | `#2e7d5b` |
| body text | `#33362e` |

More than two accent colours per video loses the hand-made feel.

## Hand

`handScale` is in board units. At `board.scale: 1.25` and 1080p, `0.42` gives a
hand about one third of the frame height — right for titles. Use `0.30–0.34` for
body-size text so the hand does not cover the line above. Body `solid` text has
no hand at all.

## Audio (optional)

```json
"audio": {"path": "vo.mp3", "start": 0.0, "music": "bed.mp3", "musicDb": -22}
```

`musicDb` is applied under the voiceover; −20 to −24 dB is the usual bed level.
Muxing is `-shortest`, so the video length is authoritative.
