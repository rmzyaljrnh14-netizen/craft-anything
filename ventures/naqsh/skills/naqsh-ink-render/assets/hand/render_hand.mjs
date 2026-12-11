// Rasterise hand.svg to hand.png at 2x for crisp downscaling.
// Requires @resvg/resvg-js (npm i @resvg/resvg-js) in the skill or a parent
// node_modules directory, or in the global npx cache.
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
const require = createRequire(import.meta.url);
let Resvg;
try { ({ Resvg } = require('@resvg/resvg-js')); }
catch { console.error('missing @resvg/resvg-js: run `npm i @resvg/resvg-js` in the skill folder'); process.exit(2); }
const here = path.dirname(new URL(import.meta.url).pathname);
const svg = fs.readFileSync(path.join(here, 'hand.svg'));
const out = process.argv[2] || path.join(here, 'hand.png');
const r = new Resvg(svg, { fitTo: { mode: 'zoom', value: 2 } });
fs.writeFileSync(out, r.render().asPng());
console.log('wrote', out);
