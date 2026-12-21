// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONFETTI: a short celebration when the first tour is finished
// =============================================================================
//
// Two cannons at the bottom corners of the window fire up and inward, two
// bursts a beat apart. Pieces arc under gravity, flutter (spin and a flip),
// drift and fade. One fixed canvas above everything, click-through, removed
// when done. Reduced motion: a brief still sprinkle that fades in and out.
// A call while one is running does nothing.

const INK = '#0a0a0a';
const SAND = '#e4e2da';
const SAND2 = '#f0efe9';
const WHITE = '#ffffff';
const CYAN = '#00a3d9';
/** The flame of the RocketRide mark. */
const FLAME = '#F93822';

/** One piece of paper in flight. */
interface Piece {
	x: number;
	y: number;
	vx: number;
	vy: number;
	g: number;
	drag: number;
	w: number;
	h: number;
	shape: 'rect' | 'strip' | 'dot';
	c: string;
	edge: string | null;
	rot: number;
	vr: number;
	tilt: number;
	vt: number;
	wob: number;
	vw: number;
	wa: number;
	t: number;
	life: number;
}

/** A colour and the thin edge that keeps a light piece readable on a light page. */
interface Tone {
	c: string;
	edge: string | null;
}

let running = false;

const rnd = (a: number, b: number): number => a + Math.random() * (b - a);

/** Weighted colours: mostly ink and sand, a touch of cyan and flame. */
function palette(dark: boolean): Array<[Tone, number]> {
	const edge = 'rgba(10,10,10,0.5)';
	return [
		[dark ? { c: '#f4f3ee', edge: 'rgba(10,10,10,0.45)' } : { c: INK, edge: null }, 30],
		[{ c: SAND, edge }, 20],
		[{ c: SAND2, edge }, 12],
		[{ c: WHITE, edge }, dark ? 8 : 16],
		[{ c: dark ? '#8f8d86' : '#3a3a38', edge: null }, dark ? 12 : 6],
		[{ c: CYAN, edge: null }, 7],
		[{ c: FLAME, edge: null }, 5],
	];
}

function pick(list: Array<[Tone, number]>): Tone {
	let total = 0;
	for (const x of list) total += x[1];
	let r = Math.random() * total;
	for (const x of list) {
		r -= x[1];
		if (r <= 0) return x[0];
	}
	return list[0][0];
}

/** Pieces fired from one corner; `delay` in seconds. */
function spawn(side: 'l' | 'r', n: number, w: number, h: number, pal: Array<[Tone, number]>, small: boolean, delay: number, life: number): Piece[] {
	const out: Piece[] = [];
	// Gravity scales with the window, so a phone and a computer arc alike
	const g = h * 1.9;
	for (let i = 0; i < n; i++) {
		const sh = Math.random();
		const shape = sh < 0.55 ? 'rect' : sh < 0.85 ? 'strip' : 'dot';
		const k = small ? 1 : 1.15;
		const col = pick(pal);
		// Leaning inward: some go high and steep, some low and long
		const a = (rnd(12, 36) * Math.PI) / 180;
		const peak = h * rnd(0.4, 0.9);
		const v = Math.sqrt(2 * g * peak) * 1.4;
		const dir = side === 'l' ? 1 : -1;
		out.push({
			x: side === 'l' ? rnd(-4, 10) : w - rnd(-4, 10),
			y: h + rnd(0, 10),
			vx: Math.sin(a) * v * dir * rnd(0.85, 1.15),
			vy: -Math.cos(a) * v,
			g,
			drag: rnd(1.0, 1.4),
			w: (shape === 'rect' ? rnd(7, 10) : shape === 'strip' ? rnd(2.6, 3.4) : rnd(5, 6.5)) * k,
			h: (shape === 'rect' ? rnd(4.5, 6.5) : shape === 'strip' ? rnd(11, 15) : 0) * k,
			shape,
			c: col.c,
			edge: col.edge,
			rot: rnd(0, Math.PI * 2),
			vr: rnd(-7, 7),
			tilt: rnd(0, Math.PI * 2),
			vt: rnd(7, 13),
			wob: rnd(0, Math.PI * 2),
			vw: rnd(3, 6),
			wa: rnd(14, 34),
			t: -delay - rnd(0, 0.06),
			life: life * rnd(0.82, 1),
		});
	}
	return out;
}

function draw(ctx: CanvasRenderingContext2D, p: Piece, alpha: number): void {
	ctx.globalAlpha = alpha;
	ctx.save();
	ctx.translate(p.x, p.y);
	ctx.rotate(p.rot);
	// The flip squashes one side, never to nothing
	const flip = Math.cos(p.tilt);
	ctx.scale(1, Math.abs(flip) < 0.12 ? 0.12 * (Math.sign(flip) || 1) : flip);
	ctx.fillStyle = p.c;
	if (p.shape === 'dot') {
		ctx.beginPath();
		ctx.arc(0, 0, p.w / 2, 0, Math.PI * 2);
		ctx.fill();
		if (p.edge) {
			ctx.lineWidth = 0.8;
			ctx.strokeStyle = p.edge;
			ctx.stroke();
		}
	} else {
		ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
		if (p.edge) {
			ctx.lineWidth = 0.8;
			ctx.strokeStyle = p.edge;
			ctx.strokeRect(-p.w / 2, -p.h / 2, p.w, p.h);
		}
	}
	ctx.restore();
}

/**
 * Fires the confetti.
 *
 * @returns False when it could not start (one is running, or no canvas).
 */
export function confetti(): boolean {
	if (running || typeof document === 'undefined' || !document.body) return false;
	const cv = document.createElement('canvas');
	const ctx = cv.getContext('2d');
	if (!ctx) return false;
	running = true;
	const w = window.innerWidth;
	const h = window.innerHeight;
	const dpr = Math.min(window.devicePixelRatio || 1, 2);
	cv.setAttribute('aria-hidden', 'true');
	cv.width = Math.round(w * dpr);
	cv.height = Math.round(h * dpr);
	const s = cv.style;
	s.position = 'fixed';
	s.top = '0';
	s.left = '0';
	s.width = `${w}px`;
	s.height = `${h}px`;
	s.zIndex = '2147483000';
	s.pointerEvents = 'none';
	s.display = 'block';
	document.body.appendChild(cv);
	ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

	const dark = document.documentElement.getAttribute('data-rr-mode') === 'dark';
	const pal = palette(dark);
	const small = w < 560;
	let raf = 0;
	const timers: number[] = [];
	const finish = (): void => {
		window.cancelAnimationFrame(raf);
		timers.forEach((t) => window.clearTimeout(t));
		if (cv.parentNode) cv.parentNode.removeChild(cv);
		running = false;
	};
	timers.push(window.setTimeout(finish, 5000));

	if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
		// No motion: pieces placed once near the sides, the canvas fades in, holds, and fades out
		const n = small ? 24 : 40;
		for (let i = 0; i < n; i++) {
			const side = i % 2 ? 'r' : 'l';
			const p = spawn(side, 1, w, h, pal, false, 0, 1)[0];
			const fx = Math.pow(Math.random(), 1.4) * 0.42;
			p.x = side === 'l' ? w * fx : w * (1 - fx);
			p.y = h * (0.2 + Math.random() * 0.75);
			draw(ctx, p, 0.9);
		}
		ctx.globalAlpha = 1;
		s.opacity = '0';
		s.transition = 'opacity .35s ease';
		raf = window.requestAnimationFrame(() => {
			raf = window.requestAnimationFrame(() => {
				s.opacity = '1';
			});
		});
		timers.push(window.setTimeout(() => (s.opacity = '0'), 900));
		timers.push(window.setTimeout(finish, 1300));
		return true;
	}

	// The first burst is the bigger one; the second comes a beat later
	const total = small ? 56 : 104;
	const life = 1.75;
	const gap = 0.24;
	const n1 = Math.round(total * 0.56);
	const n2 = total - n1;
	const ps = [...spawn('l', Math.ceil(n1 / 2), w, h, pal, small, 0, life), ...spawn('r', Math.floor(n1 / 2), w, h, pal, small, 0.03, life), ...spawn('l', Math.ceil(n2 / 2), w, h, pal, small, gap + 0.02, life), ...spawn('r', Math.floor(n2 / 2), w, h, pal, small, gap, life)];
	let last = 0;
	const tick = (now: number): void => {
		const dt = last ? Math.min((now - last) / 1000, 1 / 30) : 1 / 60;
		last = now;
		ctx.clearRect(0, 0, w, h);
		let alive = 0;
		for (const p of ps) {
			p.t += dt;
			if (p.t < 0) {
				alive++;
				continue;
			}
			if (p.t > p.life) continue;
			alive++;
			const d = Math.exp(-p.drag * dt);
			p.vx *= d;
			p.vy = p.vy * d + p.g * dt;
			// Paper floats down instead of dropping
			const term = p.g * 0.2;
			if (p.vy > term) p.vy += (term - p.vy) * Math.min(1, 4 * dt);
			p.wob += p.vw * dt;
			p.x += p.vx * dt + Math.cos(p.wob) * p.wa * dt * (p.vy > 0 ? 1 : 0.3);
			p.y += p.vy * dt;
			p.rot += p.vr * dt;
			p.tilt += p.vt * dt;
			const u = p.t / p.life;
			draw(ctx, p, u < 0.04 ? u / 0.04 : u > 0.62 ? Math.max(0, 1 - (u - 0.62) / 0.38) : 1);
		}
		ctx.globalAlpha = 1;
		if (!alive) {
			finish();
			return;
		}
		raf = window.requestAnimationFrame(tick);
	};
	raf = window.requestAnimationFrame(tick);
	return true;
}
