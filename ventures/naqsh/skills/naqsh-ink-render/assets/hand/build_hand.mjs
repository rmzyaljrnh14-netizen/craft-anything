// Draw the «نقش» marker hand as an SVG and write hand.svg.
//
// The hand holds a marker pointing up-left. The marker nib sits exactly on the
// SVG origin (0,0), so a renderer places the hand by translating the image to
// the pen point — no nib calibration needed at composition time.
// Positive x = along the arm (right/down the page), positive y = down the page.
import fs from 'node:fs';
import path from 'node:path';

const INK = '#20272b';
const SKIN = '#f0c9a4';
const SKIN_SHADE = '#dba97e';
const SLEEVE = '#1f5f63';
const CUFF = '#f4efe6';
const MARKER_BODY = '#2a3136';
const MARKER_CAP = '#e2603f';

// Long axis of the marker: nib at (0,0), barrel towards (150,150).
const ang = Math.PI / 4;

const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="420" height="420" viewBox="-20 -20 420 420">
  <!-- The pen nib is at (0,0) and the marker points up-left. The hand grips
       the barrel from above-right with the knuckles up, thumb towards the top.
       Layers: sleeve, cuff, palm, thumb, fingers over the barrel, barrel, cone. -->
  <g>
    <!-- forearm sleeve -->
    <path d="M 170 -40 L 292 -86 L 402 214 L 256 288 Z" fill="${SLEEVE}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- cuff -->
    <path d="M 196 18 L 258 -10 L 292 76 L 224 104 Z" fill="${CUFF}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- palm (knuckles up, fingers towards upper-left) -->
    <path d="M 128 8 C 106 18 96 48 104 82 C 112 118 138 144 172 150 C 210 158 244 142 256 112 C 268 80 254 44 226 22 C 200 2 158 -4 128 8 Z" fill="${SKIN}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- thumb: from the palm's lower-right over the barrel towards upper-left -->
    <path d="M 196 74 C 170 66 148 72 138 88 C 128 106 138 124 158 128 C 178 132 196 122 202 106 Z" fill="${SKIN}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- marker barrel -->
    <path d="M 56 42 L 236 138 L 218 176 L 38 84 Z" fill="${MARKER_BODY}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- cap band near the held end -->
    <path d="M 168 102 L 188 74 L 222 92 L 202 122 Z" fill="${MARKER_CAP}" stroke="${INK}" stroke-width="3" stroke-linejoin="round"/>
    <!-- index + middle fingers curling over the barrel from above -->
    <path d="M 140 6 C 128 22 126 42 136 58 C 152 78 180 84 198 74 L 196 52 C 178 60 158 54 150 40 C 144 30 144 18 148 8 Z" fill="${SKIN}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <path d="M 176 14 C 168 30 168 48 178 62 C 190 78 210 82 224 74 L 220 56 C 208 64 194 60 188 48 C 184 38 184 26 188 16 Z" fill="${SKIN}" stroke="${INK}" stroke-width="4" stroke-linejoin="round"/>
    <!-- creases -->
    <path d="M 214 40 C 210 56 212 78 224 92" fill="none" stroke="${SKIN_SHADE}" stroke-width="3.4" stroke-linecap="round"/>
    <!-- cone from the barrel end to the nib at (0,0) -->
    <path d="M 38 84 L 0 0 L 56 42 Z" fill="${SKIN_SHADE}" stroke="${INK}" stroke-width="3.4" stroke-linejoin="round"/>
    <circle cx="0" cy="0" r="3" fill="${INK}"/>
  </g>
</svg>
`;

const out = path.join(path.dirname(new URL(import.meta.url).pathname), 'hand.svg');
fs.writeFileSync(out, svg);
console.log('wrote', out);
