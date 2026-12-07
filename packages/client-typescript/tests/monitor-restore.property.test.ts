/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Monitor restore, retry and reconcile under random interleavings (R403), offline.
 *
 * A seeded generator drives a real RocketRideClient, over the fake browser
 * socket and fake timers, through random interleavings of the login replay,
 * retries, addMonitor, removeMonitor, clearAllMonitors, logout and login, with
 * every request answered in any order and some refused (final codes
 * included). A fake server keeps, per key, the type set of the last request it
 * processed, in the order the answers are released. When everything settles:
 *
 * (a) the server's set equals the registry's set for every key;
 * (b) no monitor request is sent while no login is accepted: after a logout's deauth, or while a login is
 *     not yet answered, until the login is answered;
 * (c) no timer, retry or reconcile is left;
 * (d) every reference the registry holds has a caller behind it: each type's
 *     count is the successful adds less the removes (a remove gives up a
 *     reference a landed add holds, as an app's remove does), reset by a clear.
 *
 * Declared out of scope, so excluded by construction rather than by loosening
 * the assertion:
 * - EXPLICIT_VS_EXPLICIT ("5"): two explicit requests for one key in flight
 *   together can be finished in either order. No add or remove starts for a
 *   key while another explicit request for it (an add, a remove, or the
 *   clear's [] for it) is unanswered, and a clear's request is answered only
 *   while no add or remove is in flight, so a clear never reaches a key whose
 *   add is unanswered. An add or a remove may still come between a clear's
 *   per-key sends (N1). The one overlap generated is F77's: an add in flight,
 *   optionally a remove of its type (answered at once), another add of the
 *   same type, and the first add refused in the same step. A refused add
 *   changes nothing on the server, so the order of the two cannot matter.
 * - OPTIMISTIC_RECONCILE ("5"): a reconcile sent while an add is unanswered
 *   carries its types; refusing the add then leaves them on the server. An add
 *   is refused only when no restore, retry or reconcile for its key followed it.
 * - F76: a request that times out locally and commits late. No request
 *   timeout is set, and the clock does not move while a deauth is unanswered.
 * - NO_ROLLBACK: removeMonitor and clearAllMonitors keep their local change
 *   when refused (they always have); they are never refused here.
 *
 * The stop rule is by design: a key whose restore was refused with a final
 * code, given up after six attempts, or whose reconcile was refused, is left
 * until the next login or explicit update, and compared only once resynchronised.
 */

import { RocketRideClient } from '../src/client';
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { LifecycleBrowserWebSocket, connectResult, flushLifecycleMicrotasks } from './lifecycleSocket';

const SEEDS = 2000;
const STEPS = 40;
const KEYS = ['k1', 'k2'];
const TYPES = ['a', 'b', 'c'];
const STOP_RULE_MARKERS = ['asking again cannot help', 'giving up until the next login', 'was not reconciled'];

/** A small seeded generator (mulberry32), so a failing seed replays exactly. */
function generator(seed: number): () => number {
	let state = seed >>> 0;
	return () => {
		state = (state + 0x6d2b79f5) >>> 0;
		let t = state;
		t = Math.imul(t ^ (t >>> 15), t | 1);
		t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
		return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
	};
}

/** What the driver knows about one request the client sent. */
interface Sent {
	seq: number;
	command: string;
	token?: string;
	types: string[];
	explicit: boolean;
	kind?: 'add' | 'remove' | 'clear';
	add: boolean;
	followed: boolean;
	answered: boolean;
}

describe('monitor restore under random interleavings (R403)', () => {
	let originalWindow: PropertyDescriptor | undefined;
	let originalWebSocket: PropertyDescriptor | undefined;

	beforeEach(() => {
		originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
		originalWebSocket = Object.getOwnPropertyDescriptor(globalThis, 'WebSocket');
		Object.defineProperty(globalThis, 'window', { configurable: true, value: { WebSocket: LifecycleBrowserWebSocket } });
		Object.defineProperty(globalThis, 'WebSocket', { configurable: true, value: LifecycleBrowserWebSocket });
		jest.useFakeTimers({ doNotFake: ['queueMicrotask'] });
	});

	afterEach(() => {
		jest.clearAllTimers();
		jest.useRealTimers();
		if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
		else Reflect.deleteProperty(globalThis, 'window');
		if (originalWebSocket) Object.defineProperty(globalThis, 'WebSocket', originalWebSocket);
		else Reflect.deleteProperty(globalThis, 'WebSocket');
	});

	/**
	 * Runs one seeded case and returns what failed, with its trace, or null.
	 *
	 * @param seed - The seed.
	 * @returns The failure, or null.
	 */
	async function runCase(seed: number): Promise<string | null> {
		const rng = generator(seed);
		const pick = <T>(items: T[]): T => items[Math.floor(rng() * items.length)];
		LifecycleBrowserWebSocket.instances = [];
		LifecycleBrowserWebSocket.requests = [];
		const trace: string[] = [];
		const stopped = new Set<string>();
		const client = new RocketRideClient({
			uri: 'https://one.example.test',
			onDebugMessage: (message) => {
				const at = message.indexOf('Monitor ');
				if (at >= 0 && STOP_RULE_MARKERS.some((marker) => message.includes(marker))) stopped.add(message.slice(at + 8).split(' ')[0]);
			},
		});
		const internals = client as unknown as { _monitorKeys: Map<string, Map<string, number>>; _monitorRetries: Map<string, unknown>; _monitorReconciles: Map<string, unknown>; _sendMonitorExplicit: (keyStr: string, key: unknown, types: string[]) => Promise<boolean> };

		// Every explicit request is sent synchronously inside _sendMonitorExplicit; tag it there
		let explicitKind: 'add' | 'remove' | 'clear' = 'clear';
		const explicitSeqs = new Map<number, 'add' | 'remove' | 'clear'>();
		const sendExplicit = internals._sendMonitorExplicit.bind(client);
		internals._sendMonitorExplicit = (keyStr, key, types) => {
			const before = LifecycleBrowserWebSocket.requests.length;
			const kind = explicitKind;
			explicitKind = 'clear';
			const result = sendExplicit(keyStr, key, types);
			for (const entry of LifecycleBrowserWebSocket.requests.slice(before)) explicitSeqs.set(entry.message.seq ?? -1, kind);
			return result;
		};

		const sent: Sent[] = [];
		const server = new Map<string, string[]>();
		let deauthWindow = false;
		let authAnswered = false;
		const violations: string[] = [];
		// Explicit add/remove calls in flight, per key (two at once only in the F77 step)
		const explicitInFlight = new Map<string, number>();
		const enter = (key: string): void => {
			explicitInFlight.set(key, (explicitInFlight.get(key) ?? 0) + 1);
		};
		const leave = (key: string): void => {
			const left = (explicitInFlight.get(key) ?? 0) - 1;
			if (left > 0) explicitInFlight.set(key, left);
			else explicitInFlight.delete(key);
		};
		// The types of the add in flight for a key, as the call named them (for the F77 step)
		const addTypes = new Map<string, string[]>();
		// (d): the references callers hold, per key and type: successful adds less removes
		const model = new Map<string, Map<string, number>>();
		const modelAdd = (key: string, types: string[]): void => {
			const held = model.get(key) ?? new Map<string, number>();
			for (const type of types) held.set(type, (held.get(type) ?? 0) + 1);
			model.set(key, held);
		};
		const modelRemove = (key: string, type: string): void => {
			const held = model.get(key);
			const left = (held?.get(type) ?? 0) - 1;
			if (held && left > 0) held.set(type, left);
			else held?.delete(type);
		};
		const modelHeld = (key: string): string[] => Array.from(model.get(key)?.keys() ?? []);
		// Any explicit request for the key still unanswered (an add, a remove, a clear's [], the SDK's own resend)
		const explicitPendingFor = (key: string): boolean => pending().some((item) => item.explicit && item.token === key);
		let clearInFlight = false;
		const calls: Promise<unknown>[] = [];
		let session: Promise<unknown> = Promise.resolve();
		let sessionDone = true;

		const scan = (): void => {
			for (const entry of LifecycleBrowserWebSocket.requests.slice(sent.length)) {
				const message = entry.message;
				const kind = explicitSeqs.get(message.seq ?? -1);
				const item: Sent = {
					seq: message.seq ?? -1,
					command: message.command ?? '',
					token: message.arguments?.token as string | undefined,
					types: (message.arguments?.types as string[] | undefined) ?? [],
					explicit: kind !== undefined,
					kind,
					add: kind === 'add',
					followed: false,
					answered: false,
				};
				if (item.command === 'deauth') deauthWindow = true;
				else if (item.command === 'rrext_monitor' && deauthWindow) violations.push(`#${item.seq} ${item.token} ${JSON.stringify(item.types)} sent after the deauth`);
				if (item.command === 'rrext_monitor' && !item.explicit) {
					for (const other of sent) if (other.add && !other.answered && other.token === item.token) other.followed = true;
				}
				trace.push(`send #${item.seq} ${item.command}${item.token ? ` ${item.token} ${JSON.stringify(item.types)}` : ''}${item.explicit ? ` explicit ${kind}` : ''}`);
				sent.push(item);
			}
		};
		const settle = async (): Promise<void> => {
			await flushLifecycleMicrotasks(30);
			scan();
		};
		const socket = (): LifecycleBrowserWebSocket => LifecycleBrowserWebSocket.instances[LifecycleBrowserWebSocket.instances.length - 1];
		const pending = (): Sent[] => sent.filter((item) => !item.answered);
		// A deauth is processed only after every request sent before it; a clear's request only while no add or remove is in flight
		const releasable = (): Sent[] =>
			pending().filter((item) => (item.command !== 'deauth' || !pending().some((other) => other.seq < item.seq)) && (item.kind !== 'clear' || explicitInFlight.size === 0));
		const clearPendingFor = (key: string): boolean => pending().some((item) => item.kind === 'clear' && item.token === key);
		const message = (item: Sent): import('../src/client').DAPMessage => LifecycleBrowserWebSocket.requests.find((entry) => entry.message.seq === item.seq)!.message;
		const release = (item: Sent, refuse = false, code?: string): void => {
			item.answered = true;
			if (item.command === 'auth') {
				authAnswered = true;
				deauthWindow = false;
				// A login brings every monitor back; the stop rule starts again
				stopped.clear();
				socket().respond(message(item), connectResult(`seed-${seed}`));
				trace.push(`answer #${item.seq} auth`);
			} else if (item.command === 'deauth') {
				server.clear();
				socket().respond(message(item), {});
				trace.push(`answer #${item.seq} deauth`);
			} else if (refuse) {
				socket().respond(message(item), {}, false, code ? { code } : {});
				trace.push(`refuse #${item.seq} ${item.token}${code ? ` ${code}` : ''}`);
			} else {
				server.set(item.token ?? '', item.types);
				// An explicit request processed: the server holds what the registry asked for the key, so the stop rule's
				// mark (set before this, in release order) goes. A key a clear skipped keeps its mark
				if (item.explicit) stopped.delete(`t:${item.token}`);
				socket().respond(message(item), {});
				trace.push(`answer #${item.seq} ${item.token} ${JSON.stringify(item.types)}`);
			}
		};
		const mayRefuse = (item: Sent): boolean => {
			if (item.command !== 'rrext_monitor') return false;
			if (item.explicit && !item.add) return false; // NO_ROLLBACK
			if (item.add) return !item.followed; // OPTIMISTIC_RECONCILE
			return true;
		};
		const track = (promise: Promise<unknown>, done: () => void): void => {
			calls.push(
				promise.then(
					() => done(),
					() => done()
				)
			);
		};
		const login = (): void => {
			trace.push('login');
			sessionDone = false;
			authAnswered = false;
			// (b): no monitor request until this login is answered
			deauthWindow = true;
			session = client.login('property').then(
				() => {
					sessionDone = true;
				},
				() => {
					sessionDone = true;
				}
			);
		};

		// Monitors exist before the first login
		for (const key of KEYS) {
			if (rng() >= 0.8) continue;
			const types = [pick(TYPES)];
			await client.addMonitor({ token: key }, types);
			modelAdd(key, types);
		}
		login();
		await settle();
		socket().open();
		await settle();

		for (let step = 0; step < STEPS; step += 1) {
			const live = authAnswered && !deauthWindow;
			const roll = rng();
			const key = pick(KEYS);
			if (roll < 0.15 && live && !explicitInFlight.has(key) && !explicitPendingFor(key)) {
				const types = [pick(TYPES)];
				enter(key);
				addTypes.set(key, types);
				trace.push(`add ${key} ${JSON.stringify(types)}`);
				explicitKind = 'add';
				track(
					client.addMonitor({ token: key }, types).then(() => modelAdd(key, types)),
					() => {
						leave(key);
						if (!explicitInFlight.has(key)) addTypes.delete(key);
					}
				);
			} else if (roll < 0.22 && live && !explicitInFlight.has(key) && !explicitPendingFor(key)) {
				// (d): a remove gives up a reference a landed add holds
				const held = modelHeld(key);
				if (held.length > 0) {
					const types = [pick(held)];
					enter(key);
					modelRemove(key, types[0]);
					trace.push(`remove ${key} ${JSON.stringify(types)}`);
					explicitKind = 'remove';
					track(client.removeMonitor({ token: key }, types), () => {
						leave(key);
					});
				}
			} else if (roll < 0.25 && live && explicitInFlight.size === 0 && !clearInFlight && !pending().some((item) => item.explicit)) {
				clearInFlight = true;
				model.clear();
				trace.push('clear');
				track(client.clearAllMonitors(), () => {
					clearInFlight = false;
				});
			} else if (roll < 0.29 && live && explicitInFlight.get(key) === 1 && addTypes.has(key) && !clearPendingFor(key)) {
				// F77: the add in flight is refused while a later add of its type is in flight; N2: after that add
				// landed and a remove gave up a reference (it must give up the landed add's, never the first's)
				const first = sent.find((item) => item.add && !item.answered && item.token === key);
				if (first && mayRefuse(first)) {
					const type = (addTypes.get(key) ?? [])[0];
					const n2 = rng() < 0.5;
					trace.push(`${n2 ? 'N2' : 'F77'} ${key} ${type}`);
					enter(key);
					explicitKind = 'add';
					track(
						client.addMonitor({ token: key }, [type]).then(() => modelAdd(key, [type])),
						() => leave(key)
					);
					scan();
					if (n2) {
						const second = sent.find((item) => item.add && !item.answered && item.token === key && item.seq > first.seq);
						if (second) release(second);
						await settle();
						if (modelHeld(key).includes(type)) {
							enter(key);
							modelRemove(key, type);
							explicitKind = 'remove';
							track(client.removeMonitor({ token: key }, [type]), () => leave(key));
							scan();
							const removal = sent.find((item) => item.kind === 'remove' && !item.answered && item.token === key);
							if (removal) release(removal);
							await settle();
						}
					}
					if (!first.answered && mayRefuse(first)) {
						release(first, true);
						// The SDK's resend of the key's set after the rollback (N2), answered in the same step
						await settle();
						const resend = sent.find((item) => item.explicit && !item.answered && item.token === key && item.seq > first.seq);
						if (resend && n2) release(resend);
					}
				}
			} else if (roll < 0.32 && sessionDone && live && explicitInFlight.size === 0) {
				// A logout may come while a clear is in flight: the clear must send nothing after the deauth
				trace.push('logout');
				authAnswered = false;
				sessionDone = false;
				session = client.logout().then(() => {
					sessionDone = true;
				});
			} else if (roll < 0.35 && sessionDone && !authAnswered) {
				login();
			} else if (roll < 0.38 && !live && !explicitInFlight.has(key) && !explicitPendingFor(key) && !clearInFlight) {
				// an explicit call while no login is accepted (logged out, or a login not yet answered): it records
				// locally and sends nothing; the next accepted login's replay sends the set
				const kind = pick(['add', 'remove', 'clear']);
				if (kind === 'add') {
					const types = [pick(TYPES)];
					enter(key);
					trace.push(`add ${key} ${JSON.stringify(types)} (no login)`);
					explicitKind = 'add';
					track(client.addMonitor({ token: key }, types).then(() => modelAdd(key, types)), () => leave(key));
				} else if (kind === 'remove' && modelHeld(key).length > 0) {
					const types = [pick(modelHeld(key))];
					enter(key);
					modelRemove(key, types[0]);
					trace.push(`remove ${key} ${JSON.stringify(types)} (no login)`);
					explicitKind = 'remove';
					track(client.removeMonitor({ token: key }, types), () => leave(key));
				} else if (kind === 'clear' && explicitInFlight.size === 0 && !pending().some((item) => item.explicit)) {
					clearInFlight = true;
					model.clear();
					trace.push('clear (no login)');
					track(client.clearAllMonitors(), () => {
						clearInFlight = false;
					});
				}
			} else if (roll < 0.48 && !sent.some((item) => item.command === 'deauth' && !item.answered)) {
				const ms = pick([500, 1_000, 4_000, 30_000]);
				trace.push(`tick ${ms}`);
				jest.advanceTimersByTime(ms);
			} else {
				const open = releasable();
				if (open.length > 0) {
					const item = pick(open);
					if (mayRefuse(item) && rng() < 0.3) release(item, true, rng() < 0.15 ? 'TASK_NOT_REGISTERED' : undefined);
					else release(item);
				}
			}
			await settle();
		}

		// Settle: log in if logged out, then answer everything with success until nothing is left
		for (let round = 0; round < 300; round += 1) {
			const open = releasable();
			if (open.length > 0) release(open[0]);
			else if (sessionDone && !authAnswered) login();
			else {
				trace.push('tick 60000 (settle)');
				jest.advanceTimersByTime(60_000);
			}
			await settle();
			const busy = pending().length > 0 || internals._monitorRetries.size > 0 || internals._monitorReconciles.size > 0 || !sessionDone || explicitInFlight.size > 0 || clearInFlight;
			if (!busy && authAnswered && jest.getTimerCount() === 0) break;
		}
		await Promise.all(calls);
		await session;

		const fail = (what: string): string => `seed ${seed}: ${what}\n${trace.map((line) => `  ${line}`).join('\n')}`;
		let failure: string | null = null;
		if (pending().length > 0) failure = fail(`requests left unanswered: ${pending().map((item) => item.seq).join(', ')}`);
		else if (jest.getTimerCount() > 0 || internals._monitorRetries.size > 0 || internals._monitorReconciles.size > 0) failure = fail(`left behind: ${jest.getTimerCount()} timers, ${internals._monitorRetries.size} retries, ${internals._monitorReconciles.size} reconciles`);
		else if (violations.length > 0) failure = fail(violations.join('; '));
		else {
			// (d): every reference the registry holds has a caller behind it
			for (const key of KEYS) {
				const registry = internals._monitorKeys.get(`t:${key}`) ?? new Map<string, number>();
				const held = model.get(key) ?? new Map<string, number>();
				for (const type of new Set([...registry.keys(), ...held.keys()])) {
					if ((registry.get(type) ?? 0) !== (held.get(type) ?? 0)) {
						failure = fail(`${key}: ${type} held ${registry.get(type) ?? 0} times in the registry, ${held.get(type) ?? 0} by callers`);
						break;
					}
				}
				if (failure) break;
			}
		}
		if (!failure && violations.length === 0 && pending().length === 0) {
			for (const key of KEYS) {
				if (stopped.has(`t:${key}`)) continue;
				const want = Array.from(internals._monitorKeys.get(`t:${key}`)?.keys() ?? []).sort();
				const have = [...(server.get(key) ?? [])].sort();
				if (JSON.stringify(have) !== JSON.stringify(want)) {
					failure = fail(`${key}: server ${JSON.stringify(have)}, registry ${JSON.stringify(want)}`);
					break;
				}
			}
		}
		await client.detach().catch(() => undefined);
		jest.clearAllTimers();
		return failure;
	}

	it(`keeps the server and the registry in step over ${SEEDS} seeded interleavings`, async () => {
		for (let seed = 1; seed <= SEEDS; seed += 1) {
			const failure = await runCase(seed);
			// On a failure this prints the seed and its trace
			if (failure) expect(failure).toBeNull();
		}
	}, 120_000);
});
