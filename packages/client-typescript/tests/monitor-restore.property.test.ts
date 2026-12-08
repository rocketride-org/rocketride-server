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
 * Monitor restore, retry and the drain rule under random interleavings (R403), offline.
 *
 * A seeded generator drives a real RocketRideClient, over the fake browser
 * socket and fake timers, through random interleavings of the login replay,
 * retries, addMonitor, removeMonitor, clearAllMonitors, logout and login, with
 * every request committed in any order and any of them refused (final codes
 * included), and an answer sometimes held back, to reach the client after
 * answers the server committed later. Updates for one key overlap freely: adds of the same or different
 * types, removes, a clear. A fake server keeps, per key, the type set of the
 * last request it processed, in the order the answers are released. When
 * everything settles:
 *
 * (a) the server's set equals the registry's set for every key;
 * (b) no monitor request is sent while no login is accepted: after a logout's deauth, or while a login is
 *     not yet answered, until the login is answered;
 * (c) no timer, retry or request is left;
 * (d) every reference the registry holds has a caller behind it: each type's
 *     count is the successful adds less the removes (a remove gives up a
 *     reference a landed add holds, as an app's remove does), reset by a clear
 *     (an add still in flight when the clear starts holds nothing after it).
 *
 * Declared out of scope, so excluded by construction rather than by loosening
 * the assertion:
 * - A request that times out locally and commits late. No request timeout is
 *   set, and the clock does not move while a deauth is unanswered.
 * - A remove issued before the caller's own add is answered: a remove here
 *   gives up only a type a landed add holds.
 *
 * The stop rule is by design: a key whose restore was refused with a final
 * code, given up after six attempts, or whose resync was refused, is left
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

/** Which method sent a monitor request: an explicit call (add, remove, clear), or the SDK's own restore, retry or resync. */
type Kind = 'add' | 'remove' | 'clear' | 'restore' | 'retry' | 'resync';

/** What the driver knows about one request the client sent. */
interface Sent {
	seq: number;
	command: string;
	token?: string;
	types: string[];
	explicit: boolean;
	kind: Kind;
	add: boolean;
	/** The server committed it (its set is the server's, or it was refused). */
	committed: boolean;
	/** Its answer reached the client. */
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
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_monitorRetries: Map<string, unknown>;
			_monitorInFlight: Map<string, number>;
			_sendMonitor: (keyStr: string, key: unknown, types: string[]) => Promise<boolean>;
			_resyncMonitor: (keyStr: string, key: unknown, types: string[]) => Promise<void>;
			_retryMonitorRestore: (keyStr: string, retry: unknown) => Promise<void>;
		};

		// Every monitor request is sent synchronously inside _sendMonitor; tag it there with the method that asked. An
		// explicit call, a resync and a retry each set the kind around their synchronous start; a request with no kind
		// set is a later key of a clear's loop ([] always) or of the login replay (never [])
		let sending: Kind | null = null;
		const kinds = new Map<number, Kind>();
		const sendMonitor = internals._sendMonitor.bind(client);
		internals._sendMonitor = (keyStr, key, types) => {
			const before = LifecycleBrowserWebSocket.requests.length;
			const kind: Kind = sending ?? (types.length === 0 ? 'clear' : 'restore');
			sending = null;
			const result = sendMonitor(keyStr, key, types);
			for (const entry of LifecycleBrowserWebSocket.requests.slice(before)) kinds.set(entry.message.seq ?? -1, kind);
			return result;
		};
		const as = <T>(kind: Kind, call: () => T): T => {
			const outer = sending;
			sending = kind;
			try {
				return call();
			} finally {
				sending = outer;
			}
		};
		const resync = internals._resyncMonitor.bind(client);
		internals._resyncMonitor = (keyStr, key, types) => as('resync', () => resync(keyStr, key, types));
		const retryRestore = internals._retryMonitorRestore.bind(client);
		internals._retryMonitorRestore = (keyStr, retry) => as('retry', () => retryRestore(keyStr, retry));
		// What a clear resets: an add in flight when the clear starts holds nothing after it
		let clears = 0;

		const sent: Sent[] = [];
		const server = new Map<string, string[]>();
		let deauthWindow = false;
		let authAnswered = false;
		const violations: string[] = [];
		// Explicit add/remove calls in flight, per key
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
		let clearInFlight = false;
		const calls: Promise<unknown>[] = [];
		let session: Promise<unknown> = Promise.resolve();
		let sessionDone = true;

		const scan = (): void => {
			for (const entry of LifecycleBrowserWebSocket.requests.slice(sent.length)) {
				const message = entry.message;
				const kind = kinds.get(message.seq ?? -1) ?? 'restore';
				const item: Sent = {
					seq: message.seq ?? -1,
					command: message.command ?? '',
					token: message.arguments?.token as string | undefined,
					types: (message.arguments?.types as string[] | undefined) ?? [],
					explicit: kind === 'add' || kind === 'remove' || kind === 'clear',
					kind,
					add: kind === 'add',
					committed: false,
					answered: false,
				};
				if (item.command === 'deauth') deauthWindow = true;
				else if (item.command === 'rrext_monitor' && deauthWindow) violations.push(`#${item.seq} ${item.token} ${JSON.stringify(item.types)} sent after the deauth`);
				const via = item.command !== 'rrext_monitor' ? '' : item.explicit ? ` explicit ${kind}` : ` ${kind}`;
				trace.push(`send #${item.seq} ${item.command}${item.token ? ` ${item.token} ${JSON.stringify(item.types)}` : ''}${via}`);
				sent.push(item);
			}
		};
		const settle = async (): Promise<void> => {
			await flushLifecycleMicrotasks(30);
			scan();
		};
		const socket = (): LifecycleBrowserWebSocket => LifecycleBrowserWebSocket.instances[LifecycleBrowserWebSocket.instances.length - 1];
		const pending = (): Sent[] => sent.filter((item) => !item.answered);
		// A deauth is processed only after every request sent before it
		const uncommitted = (): Sent[] => sent.filter((item) => !item.committed);
		const releasable = (): Sent[] => uncommitted().filter((item) => item.command !== 'deauth' || !uncommitted().some((other) => other.seq < item.seq));
		// Committed requests whose answer is held back: the server answers them later, after answers it committed after them
		const late: Array<{ item: Sent; refuse: boolean; code?: string }> = [];
		const message = (item: Sent): import('../src/client').DAPMessage => LifecycleBrowserWebSocket.requests.find((entry) => entry.message.seq === item.seq)!.message;
		// The server's answer reaching the client
		const deliver = (item: Sent, refuse: boolean, code?: string): void => {
			item.answered = true;
			if (refuse) {
				socket().respond(message(item), {}, false, code ? { code } : {});
				trace.push(`refuse #${item.seq} ${item.token}${code ? ` ${code}` : ''}`);
			} else {
				socket().respond(message(item), {});
				trace.push(`answer #${item.seq} ${item.token} ${JSON.stringify(item.types)}`);
			}
		};
		// The server commits the request; a monitor request's answer may be held back (later) and delivered out of order
		const release = (item: Sent, refuse = false, code?: string, later = false): void => {
			item.committed = true;
			if (item.command === 'rrext_monitor') {
				if (!refuse) {
					server.set(item.token ?? '', item.types);
					// An explicit request processed: the server holds what the registry asked for the key, so the stop rule's
					// mark (set before this, in release order) goes. A key a clear skipped keeps its mark
					if (item.explicit) stopped.delete(`t:${item.token}`);
				}
				if (later) {
					late.push({ item, refuse, code });
					trace.push(`commit #${item.seq} ${item.token}${refuse ? ' (refused)' : ` ${JSON.stringify(item.types)}`}, answer held back`);
				} else deliver(item, refuse, code);
				return;
			}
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
			}
		};
		const mayRefuse = (item: Sent): boolean => item.command === 'rrext_monitor';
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

		// An app's add: its references count once it lands, unless a clear started while it was in flight
		const doAdd = (key: string, types: string[], note = ''): void => {
			enter(key);
			addTypes.set(key, types);
			trace.push(`add ${key} ${JSON.stringify(types)}${note}`);
			const epoch = clears;
			track(
				as('add', () => client.addMonitor({ token: key }, types)).then(() => {
					if (epoch === clears) modelAdd(key, types);
				}),
				() => {
					leave(key);
					if (!explicitInFlight.has(key)) addTypes.delete(key);
				}
			);
			scan();
		};
		// (d): an app's remove gives up a reference a landed add holds
		const doRemove = (key: string, type: string, note = ''): void => {
			enter(key);
			modelRemove(key, type);
			trace.push(`remove ${key} ${JSON.stringify([type])}${note}`);
			track(
				as('remove', () => client.removeMonitor({ token: key }, [type])),
				() => leave(key)
			);
			scan();
		};
		const doClear = (note = ''): void => {
			clearInFlight = true;
			clears += 1;
			model.clear();
			trace.push(`clear${note}`);
			track(
				as('clear', () => client.clearAllMonitors()),
				() => {
					clearInFlight = false;
				}
			);
			scan();
		};
		const newest = (kind: Kind, key: string): Sent | undefined => sent.filter((item) => item.kind === kind && !item.committed && item.token === key).pop();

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
			if (roll < 0.15 && live) {
				// Any add, whatever else for the key is in flight: adds of the same or different types overlap
				doAdd(key, [pick(TYPES)]);
			} else if (roll < 0.22 && live) {
				const held = modelHeld(key);
				if (held.length > 0) doRemove(key, pick(held));
			} else if (roll < 0.25 && live && !clearInFlight) {
				const held = Array.from(internals._monitorKeys.keys());
				const variant = held.length >= 2 ? rng() : 1;
				const emptying = variant < 0.2;
				const putBack = variant >= 0.2 && variant < 0.4;
				doClear(emptying ? ', with a remove that empties a later key refused' : putBack ? ', with an add that puts a later key back refused' : '');
				if (putBack || emptying) {
					// While the clear's [] for the first key is unanswered, the later key is added again; the clear then
					// reaches it and skips it. Either the add is refused, or it lands and a remove empties the key and is refused
					const later = held[1].slice(2);
					const type = pick(TYPES);
					await settle();
					doAdd(later, [type]);
					const add = newest('add', later);
					const first = newest('clear', held[0].slice(2));
					if (emptying) {
						if (add) release(add);
						await settle();
						if (modelHeld(later).includes(type)) {
							doRemove(later, type);
							const removal = newest('remove', later);
							if (first) release(first);
							await settle();
							if (removal) release(removal, true);
						}
					} else {
						if (first) release(first);
						await settle();
						if (add) release(add, true);
					}
				}
			} else if (roll < 0.29 && live && explicitInFlight.get(key) === 1 && addTypes.has(key)) {
				// An add in flight is refused while a later add of its type is in flight; or, after that later add
				// landed and a remove gave up a reference (it must give up the landed add's, never the first's)
				const first = newest('add', key);
				if (first) {
					const type = (addTypes.get(key) ?? [])[0];
					const landed = rng() < 0.5;
					trace.push(`${landed ? 'second add lands, then a remove' : 'second add'} ${key} ${type}`);
					doAdd(key, [type]);
					if (landed) {
						const second = newest('add', key);
						if (second && second !== first) release(second);
						await settle();
						if (modelHeld(key).includes(type)) {
							doRemove(key, type);
							const removal = newest('remove', key);
							if (removal) release(removal);
							await settle();
						}
					}
					if (!first.answered) {
						release(first, true);
						await settle();
						// The key drained: the SDK's resync, which a newer add may overtake (the server finishing the resync last)
						const resync = newest('resync', key);
						if (resync && rng() < 0.5) {
							doAdd(key, [pick(TYPES)], ' (overtakes the resync)');
							const later = newest('add', key);
							if (later) release(later);
							await settle();
							release(resync);
						}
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
			} else if (roll < 0.38 && !live) {
				// An explicit call while no login is accepted (logged out, or a login not yet answered): it records
				// locally and sends nothing; the next accepted login's replay sends the set
				const kind = pick(['add', 'remove', 'clear']);
				if (kind === 'add') doAdd(key, [pick(TYPES)], ' (no login)');
				else if (kind === 'remove' && modelHeld(key).length > 0) doRemove(key, pick(modelHeld(key)), ' (no login)');
				else if (kind === 'clear' && !clearInFlight) doClear(' (no login)');
			} else if (roll < 0.48 && !sent.some((item) => item.command === 'deauth' && !item.answered)) {
				const ms = pick([500, 1_000, 4_000, 30_000]);
				trace.push(`tick ${ms}`);
				jest.advanceTimersByTime(ms);
			} else {
				const open = releasable();
				if (late.length > 0 && (open.length === 0 || rng() < 0.4)) {
					// A held-back answer reaches the client, after answers the server committed later
					const [held] = late.splice(Math.floor(rng() * late.length), 1);
					deliver(held.item, held.refuse, held.code);
				} else if (open.length > 0) {
					const item = pick(open);
					const later = rng() < 0.3;
					if (mayRefuse(item) && rng() < 0.3) release(item, true, rng() < 0.15 ? 'TASK_NOT_REGISTERED' : undefined, later);
					else release(item, false, undefined, later);
				}
			}
			await settle();
		}

		// Settle: log in if logged out, then answer everything with success until nothing is left
		for (let round = 0; round < 300; round += 1) {
			const open = releasable();
			if (late.length > 0) {
				const held = late.shift()!;
				deliver(held.item, held.refuse, held.code);
			} else if (open.length > 0) release(open[0]);
			else if (sessionDone && !authAnswered) login();
			else {
				trace.push('tick 60000 (settle)');
				jest.advanceTimersByTime(60_000);
			}
			await settle();
			const busy = pending().length > 0 || internals._monitorRetries.size > 0 || internals._monitorInFlight.size > 0 || !sessionDone || explicitInFlight.size > 0 || clearInFlight;
			if (!busy && authAnswered && jest.getTimerCount() === 0) break;
		}
		await Promise.all(calls);
		await session;

		const fail = (what: string): string => `seed ${seed}: ${what}\n${trace.map((line) => `  ${line}`).join('\n')}`;
		let failure: string | null = null;
		if (pending().length > 0) failure = fail(`requests left unanswered: ${pending().map((item) => item.seq).join(', ')}`);
		else if (jest.getTimerCount() > 0 || internals._monitorRetries.size > 0 || internals._monitorInFlight.size > 0) failure = fail(`left behind: ${jest.getTimerCount()} timers, ${internals._monitorRetries.size} retries, ${internals._monitorInFlight.size} keys with requests in flight`);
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
