// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// TOOLS — the header art of the builtin introduction pages
// =============================================================================
//
// Four views of one landscape: a teal-to-rose sky over four stippled land bands. Every band meets
// the left and right edge of its scene at the same height (EDGE), so the scenes join end to end.
// Each scene stands its page's subject in that land: the agent's planet, app windows on a ridge,
// one node opened up, a pipeline strung across a valley.
//
// Host-safe: plain strings. Inline SVG with no fetches, no <image> and no script. The scene is
// 1440 x 360 and is cropped by the header (xMidYMax slice): the subject stays inside x 340..1100,
// y 60..360, which is what a 440px pane and a 1600px pane both keep.
// =============================================================================

/** Line and paper colours of everything drawn on the land. */
const INK = '#1d3e61';
const PAPER = '#f6f5f1';
const TEAL = '#3a8d97';
const ROSE = '#cbb7b4';

/** Where each land band (far to near) meets the left and right edge of a scene. */
const EDGE = [214, 262, 318, 344];

/** The nearest band, the same in every scene. */
const NEAR = 'C240 344 420 334 600 336S900 356 1080 346S1340 344 1440 344';

/** A scene's subject, drawn between the far land (behind it) and the near land (in front of it). */
interface Scene {
	/** The top edge of the three far bands from x=0 to x=1440, as path commands that start and end at EDGE. */
	land: [string, string, string];
	/** Drawn in the sky, behind all the land. */
	sky?: string;
	/** Drawn standing on the two far bands. */
	mid: string;
	/** Drawn in front of everything. */
	fore?: string;
}

/** The whole <svg> of one scene. `id` prefixes every id in it. */
function scene(id: string, s: Scene): string {
	const grad = (i: number, y: number, from: string, to: string) => `<linearGradient id="${id}g${i}" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="${y}" y2="368"><stop offset="0" stop-color="${from}"/><stop offset="1" stop-color="${to}"/></linearGradient>`;
	const band = (i: number) => `<path fill="url(#${id}g${i})" d="M-40 ${EDGE[i]}H0${s.land[i] ?? NEAR}H1480V420H-40Z"/>`;
	return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1440 360" preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false">
<defs>
<linearGradient id="${id}s" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#8fc6c1"/><stop offset=".26" stop-color="#b3d5cf"/><stop offset=".45" stop-color="#dccfc9"/><stop offset=".6" stop-color="#cfb9b5"/><stop offset=".78" stop-color="#a58c8f"/></linearGradient>
${grad(0, 150, '#7fa5a1', '#31767f')}${grad(1, 200, '#3a8d97', '#204870')}${grad(2, 270, '#74bdb7', '#3c9199')}${grad(3, 325, '#265982', '#1d3e61')}
<filter id="${id}f" filterUnits="userSpaceOnUse" x="-20" y="-20" width="1480" height="400" color-interpolation-filters="sRGB"><feTurbulence type="fractalNoise" baseFrequency=".85" numOctaves="2" seed="7"/><feDisplacementMap in="SourceGraphic" scale="6" xChannelSelector="R" yChannelSelector="G"/></filter>
</defs>
<path fill="url(#${id}s)" d="M-40-40h1520v460H-40z"/>
<g fill="none" stroke-linecap="round" stroke-linejoin="round">${s.sky || ''}</g>
<g filter="url(#${id}f)">${band(0)}${band(1)}</g>
<g fill="none" stroke-linecap="round" stroke-linejoin="round">${s.mid}</g>
<g filter="url(#${id}f)">${band(2)}${band(3)}</g>
${s.fore ? `<g fill="none" stroke-linecap="round" stroke-linejoin="round">${s.fore}</g>` : ''}
</svg>`;
}

// =============================================================================
// PARTS
// =============================================================================

/** Two decimals at most, so the strings stay short. */
const r = (n: number) => Math.round(n * 100) / 100;

/** A soft shadow where something meets the ground. */
const ground = (x: number, y: number, rx: number) => `<ellipse cx="${x}" cy="${y}" rx="${r(rx)}" ry="${r(Math.max(2, rx / 14))}" fill="${INK}" fill-opacity=".28"/>`;

/** A pipeline node as the canvas draws it: icon, name, an input port on the left, an output on the right. */
function node(cx: number, bottom: number, k = 1, tint = TEAL): string {
	return `${ground(cx, bottom + 1, 50 * k)}<g transform="translate(${cx} ${bottom}) scale(${k})" stroke="${INK}" stroke-width="${r(1.3 / k)}">
<rect x="-52" y="-50" width="104" height="50" rx="8" fill="${PAPER}"/>
<rect x="-40" y="-38" width="13" height="13" rx="3.5" fill="${tint}" stroke="none"/>
<path d="M-20-34.500h34" stroke-width="4" stroke-opacity=".85"/><path d="M-20-27h20M-40-14h64" stroke-width="3" stroke-opacity=".28"/>
<circle cx="-52" cy="-25" r="4.2" fill="${PAPER}"/><circle cx="52" cy="-25" r="4.2" fill="${INK}"/></g>`;
}

/** A lane: the curve the canvas draws from an output port to an input port. */
function lane(x1: number, y1: number, x2: number, y2: number, bend = 0.5): string {
	const d = Math.abs(x2 - x1) * bend;
	const p = `d="M${x1} ${y1}C${r(x1 + d)} ${y1} ${r(x2 - d)} ${y2} ${x2} ${y2}"`;
	return `<path ${p} stroke="${INK}" stroke-opacity=".35" stroke-width="4"/><path ${p} stroke="${PAPER}" stroke-width="1.8"/>`;
}

/** The port a node(cx, bottom, k) offers: 'in' on its left, 'out' on its right. */
const port = (cx: number, bottom: number, k: number, side: 'in' | 'out'): [number, number] => [r(cx + (side === 'in' ? -52 : 52) * k), r(bottom - 25 * k)];

/** A lane from one node's output to another's input. */
function wire(a: [number, number, number], b: [number, number, number], bend?: number): string {
	const [x1, y1] = port(a[0], a[1], a[2], 'out');
	const [x2, y2] = port(b[0], b[1], b[2], 'in');
	return lane(x1, y1, x2, y2, bend);
}

/** An app window on two legs: a title bar with its three dots, and `body` drawn in a w x h box below it. */
function win(x: number, y: number, w: number, h: number, legs: number, body: string): string {
	const foot = y + h + legs;
	return `<path d="M${r(x + w * 0.22)} ${y + h}V${foot}M${r(x + w * 0.78)} ${y + h}V${foot}" stroke="${INK}" stroke-width="2"/>${ground(x + w / 2, foot, w * 0.42)}
<g transform="translate(${x} ${y})" stroke="${INK}" stroke-width="1.3"><rect width="${w}" height="${h}" rx="7" fill="${PAPER}"/>
<path d="M0 15H${w}" stroke-opacity=".3"/><path d="M9 7.500h.01M16 7.500h.01M23 7.500h.01" stroke-width="3.4" stroke-opacity=".45"/>${body}</g>`;
}

/** Text standing in for words: rounded bars. Each entry is [x, y, length]. */
const bars = (rows: Array<[number, number, number]>, o = 0.3, w = 3) => `<path d="${rows.map(([x, y, l]) => `M${x} ${y}h${l}`).join('')}" stroke-width="${w}" stroke-opacity="${o}"/>`;

// =============================================================================
// SCENES
// =============================================================================

/** What the app windows show: a chat, a table with a status column, a chart, a form, a list. */
const CHAT = `<rect x="14" y="27" width="84" height="20" rx="6" fill="${INK}" fill-opacity=".1" stroke="none"/><rect x="92" y="54" width="104" height="20" rx="6" fill="${TEAL}" stroke="none"/>${bars([[22, 37, 56]])}${bars([[100, 64, 80]], 0.9)}<rect x="14" y="88" width="182" height="20" rx="6" stroke-opacity=".4"/>${bars([[24, 98, 60]], 0.22)}<circle cx="184" cy="98" r="5" fill="${INK}" stroke="none"/>`;
const TABLE = `${bars([[12, 27, 34]], 0.8, 3.5)}<path d="M12 39H138M12 54H138M12 69H138" stroke-opacity=".2" stroke-width="1"/>${bars([
	[12, 46.5, 44],
	[12, 61.5, 56],
	[12, 76.5, 38],
])}<path d="M106 46.500h26M106 76.500h26" stroke="${TEAL}" stroke-width="7"/><path d="M106 61.500h26" stroke="${ROSE}" stroke-width="7"/>`;
const CHART = `${bars([[12, 27, 40]], 0.8, 3.5)}<path d="M12 90H154" stroke-opacity=".3" stroke-width="1"/><path d="M24 90V66M48 90V52M72 90V60M96 90V42M120 90V48" stroke="${TEAL}" stroke-width="13" stroke-linecap="butt"/><path d="M144 90V34" stroke="${INK}" stroke-width="13" stroke-linecap="butt"/>`;
const FORM = `${bars([[10, 25, 28]], 0.8, 3)}<rect x="10" y="33" width="80" height="12" rx="3.5" stroke-opacity=".4" stroke-width="1"/><rect x="10" y="51" width="38" height="11" rx="3.5" fill="${INK}" stroke="none"/>`;
const LIST = `${bars([[10, 25, 30]], 0.8, 3)}${bars([
	[22, 36, 52],
	[22, 46, 40],
	[22, 56, 58],
])}<path d="M12 36h.01M12 46h.01M12 56h.01" stroke="${TEAL}" stroke-width="5"/>`;

/** Agent: the Ringlet planet (AgentMascot's geometry, ready state) risen over the hills. */
const RINGLET = `<g transform="translate(720 156) scale(10) translate(-12 -12)" stroke="${INK}" stroke-width=".2">
<circle cx="12" cy="12" r="6" fill="${PAPER}"/>
<g transform="rotate(-12 12 12)"><path d="M2.4 12A9.6 2.8 0 0 0 21.6 12" stroke="${PAPER}" stroke-width=".7" stroke-linecap="butt"/><path d="M6.452 9.715A9.6 2.8 0 1 0 17.548 9.715"/></g>
<ellipse cx="9.250" cy="12.1" rx="1.050" ry=".55" fill="${ROSE}" stroke="none"/><ellipse cx="14.750" cy="12.1" rx="1.050" ry=".55" fill="${ROSE}" stroke="none"/>
<ellipse cx="10.2" cy="10.6" rx=".65" ry=".85" fill="${INK}" stroke="none"/><ellipse cx="13.8" cy="10.6" rx=".65" ry=".85" fill="${INK}" stroke="none"/>
<path d="M11 12.500Q12 13.3 13 12.5"/>
<path d="M19 3.200Q19.3 4.6 20.7 4.900Q19.3 5.2 19 6.600Q18.7 5.2 17.3 4.900Q18.7 4.6 19 3.200Z" fill="${PAPER}" stroke-width=".14"/></g>`;

/** The planet's own star, scattered small. */
const STARS = `<path d="${[
	[512, 118, 1.6],
	[930, 104, 2.2],
	[1040, 160, 1.3],
	[404, 110, 1.2],
	[596, 150, 1],
]
	.map(([x, y, k]) => `M${x} ${y}m0 ${r(-3.4 * k)}q${r(0.3 * k)} ${r(2.8 * k)} ${r(3.4 * k)} ${r(3.4 * k)}q${r(-3.1 * k)} ${r(0.6 * k)} ${r(-3.4 * k)} ${r(3.4 * k)}q${r(-0.3 * k)} ${r(-2.8 * k)} ${r(-3.4 * k)} ${r(-3.4 * k)}q${r(3.1 * k)} ${r(-0.6 * k)} ${r(3.4 * k)} ${r(-3.4 * k)}z`)
	.join('')}" fill="${PAPER}" fill-opacity=".9"/>`;

const AGENT: Scene = {
	land: ['C160 214 300 198 450 198S640 206 720 206S1000 222 1140 212S1340 214 1440 214', 'C220 262 340 232 480 236S800 282 980 262S1300 262 1440 262', 'C200 318 420 332 560 318S860 280 1040 292S1340 318 1440 318'],
	sky: `${STARS}${RINGLET}`,
	mid: `${win(388, 150, 100, 64, 16, FORM)}${wire([942, 262, 0.66], [1056, 258, 0.66])}${node(942, 262, 0.66)}${node(1056, 258, 0.66, INK)}`,
};

/** Apps: app windows standing on the ridge. */
const APPS: Scene = {
	land: ['C120 214 170 170 270 170S540 240 720 240S1070 164 1190 164S1360 214 1440 214', 'C180 262 320 226 470 222S820 232 960 240S1260 262 1440 262', 'C260 318 420 300 580 306S840 332 980 318S1180 286 1280 290S1400 318 1440 318'],
	mid: `${win(220, 92, 100, 64, 15, FORM)}${win(1140, 90, 100, 62, 13, LIST)}${win(700, 124, 150, 88, 18, TABLE)}${win(884, 116, 166, 102, 24, CHART)}${win(452, 88, 210, 120, 18, CHAT)}`,
};

/** Nodes: one node opened up, a lane in on its left port and lanes out of its right ports. */
const OPEN_NODE = `${ground(720, 258, 150)}<g stroke="${INK}" stroke-width="1.4">
<rect x="580" y="102" width="280" height="154" rx="11" fill="${PAPER}"/><path d="M580 146H860" stroke-opacity=".25"/>
<rect x="596" y="114" width="21" height="21" rx="5.5" fill="${TEAL}" stroke="none"/><path d="M628 120h74" stroke-width="5.5" stroke-opacity=".88"/><path d="M628 131h46" stroke-width="3.5" stroke-opacity=".28"/>
${bars([
	[598, 170, 50],
	[598, 200, 38],
	[598, 230, 58],
])}
<rect x="676" y="160" width="168" height="20" rx="5" stroke-opacity=".4" stroke-width="1.1"/><path d="M686 170h58" stroke-width="3" stroke-opacity=".6"/><path d="M827 168l4 4 4-4" stroke-opacity=".6"/>
<rect x="676" y="190" width="168" height="20" rx="5" stroke-opacity=".4" stroke-width="1.1"/><path d="M686 200h92" stroke-width="3" stroke-opacity=".6"/>
<rect x="676" y="221" width="32" height="18" rx="9" fill="${TEAL}" stroke="none"/><circle cx="699" cy="230" r="6" fill="${PAPER}" stroke="none"/>
<circle cx="580" cy="200" r="5.5" fill="${INK}"/><circle cx="860" cy="170" r="5.5" fill="${INK}"/><circle cx="860" cy="230" r="5.5" fill="${INK}"/></g>`;

const NODES: Scene = {
	land: ['C180 214 380 176 560 180S900 232 1080 206S1340 214 1440 214', 'C200 262 420 264 560 252S660 244 720 244S900 250 1020 262S1300 262 1440 262', 'C120 318 200 280 340 284S640 340 800 338S1240 318 1440 318'],
	mid: `${lane(...port(250, 198, 0.7, 'out'), 574, 190)}${lane(866, 160, ...port(1170, 208, 0.7, 'in'))}${lane(866, 220, 1460, 180, 0.4)}${node(250, 198, 0.7)}${node(1170, 208, 0.7)}<g transform="translate(0 -10)">${OPEN_NODE}</g>`,
};

/** Pipelines: nodes on the hilltops, their lanes crossing the valley between them. */
const P: Array<[number, number, number]> = [
	[170, 162, 0.62],
	[440, 206, 1],
	[720, 302, 1.12],
	[1000, 214, 1],
	[1290, 152, 0.62],
];

const PIPELINES: Scene = {
	land: ['C60 214 90 160 170 160S520 222 720 222S1190 150 1290 150S1400 214 1440 214', 'C150 262 310 204 440 204S610 300 720 300S870 212 1000 212S1280 262 1440 262', 'C200 318 400 346 530 330S640 300 720 300S850 318 930 332S1280 318 1440 318'],
	mid: `${wire(P[0], P[1])}${lane(-20, 120, ...port(...P[0], 'in'))}${wire(P[3], P[4])}${lane(...port(...P[4], 'out'), 1460, 110)}${node(...P[0])}${node(...P[4])}${node(...P[1])}${node(...P[3], INK)}`,
	fore: `${wire(P[1], P[2], 0.6)}${wire(P[2], P[3], 0.6)}${node(...P[2])}`,
};

/** Each page's header art: one inline <svg>, decorative (aria-hidden). */
export const INTRO_SCENES = {
	agent: scene('rra', AGENT),
	apps: scene('rrp', APPS),
	nodes: scene('rrn', NODES),
	pipelines: scene('rrl', PIPELINES),
};
