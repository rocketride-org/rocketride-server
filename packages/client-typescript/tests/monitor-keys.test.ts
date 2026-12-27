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
 * Monitor key scope tests — no server required.
 *
 * The scope IS the kind: a MonitorKey with teamId addresses the team's
 * DEPLOYED run; without it, the caller's own dev run. These tests pin the
 * wire arguments and, critically, the key-string ENCODE/DECODE round-trip:
 * reconnect replays subscriptions through that pair, so an encoder-only
 * change would silently drop the team scope after a reconnect.
 */

import { RocketRideClient, MonitorKey } from '../src/client';
import { describe, it, expect } from '@jest/globals';

/**
 * Build a detached client shell: prototype methods available, no socket.
 * Captures rrext_monitor calls instead of sending them.
 */
function makeClientShell(): { client: RocketRideClient; calls: Array<{ args?: unknown; opts?: unknown }> } {
	const calls: Array<{ args?: unknown; opts?: unknown }> = [];
	const client = Object.create(RocketRideClient.prototype) as RocketRideClient;
	(client as unknown as { isConnected: () => boolean }).isConnected = () => true;
	(client as unknown as { call: (cmd: string, args?: unknown, opts?: unknown) => Promise<void> }).call = async (
		_cmd: string,
		args?: unknown,
		opts?: unknown,
	) => {
		calls.push({ args, opts });
	};
	// Monitor requests go out through _callMonitor; record them in the shape call() was given
	(client as unknown as { _callMonitor: (args: unknown, token?: string) => Promise<void> })._callMonitor = async (args: unknown, token?: string) => {
		calls.push({ args, opts: token === undefined ? undefined : { token } });
	};
	(client as unknown as { _monitorKeys: Map<string, Map<string, number>> })._monitorKeys = new Map();
	(client as unknown as { _monitorAdds: Map<string, unknown>; _monitorAddId: number })._monitorAdds = new Map();
	(client as unknown as { _monitorAddId: number })._monitorAddId = 0;
	(client as unknown as { _monitorAddsLanded: Set<number> })._monitorAddsLanded = new Set();
	(client as unknown as { _setEventsTails: Map<string, Promise<void>> })._setEventsTails = new Map();
	(client as unknown as { _setEventsJournals: Map<string, unknown> })._setEventsJournals = new Map();
	// The restore-retry registry the constructor would make
	(client as unknown as { _monitorRetries: Map<string, unknown>; _monitorRestoreGeneration: number })._monitorRetries = new Map();
	(client as unknown as { _monitorRestoreGeneration: number })._monitorRestoreGeneration = 0;
	(client as unknown as { _monitorSession: number })._monitorSession = 0;
	(client as unknown as { _monitorSessionLive: boolean })._monitorSessionLive = true;
	(client as unknown as { _monitorAcked: Map<string, string[]> })._monitorAcked = new Map();
	(client as unknown as { _monitorInFlight: Map<string, number> })._monitorInFlight = new Map();
	(client as unknown as { _monitorOverlapped: Set<string> })._monitorOverlapped = new Set();
	return { client, calls };
}

/**
 * Register a minimal lifecycle operation as the client's current one.
 *
 * `_resubscribeAllMonitors` aborts when its operation is no longer current, so a
 * white-box caller has to supply the operation the reconnect would have owned.
 */
function makeCurrentOperation(client: RocketRideClient): unknown {
	const operation = { generation: 1, authRequestSent: true, settled: false, accepted: true };
	const internals = client as unknown as { _lifecycleOperation: unknown; _lifecycleGeneration: number };
	internals._lifecycleOperation = operation;
	internals._lifecycleGeneration = operation.generation;
	return operation;
}

/** Round-trip a key through the private encode/decode pair. */
function roundTrip(key: MonitorKey): MonitorKey | null {
	const proto = RocketRideClient.prototype as unknown as {
		_monitorKeyToString(key: MonitorKey): string;
		_monitorStringToKey(keyStr: string): MonitorKey | null;
	};
	return proto._monitorStringToKey(proto._monitorKeyToString(key));
}

describe('monitor key scope', () => {
	it('round-trips a dev key (no teamId)', () => {
		expect(roundTrip({ projectId: 'proj-1', source: 'src-1' })).toEqual({ projectId: 'proj-1', source: 'src-1' });
	});

	it('round-trips a team-scoped key', () => {
		expect(roundTrip({ projectId: 'proj-1', source: 'src-1', teamId: 'team-1' })).toEqual({
			projectId: 'proj-1',
			source: 'src-1',
			teamId: 'team-1',
		});
	});

	it('round-trips a team-scoped pipe key', () => {
		expect(roundTrip({ projectId: 'proj-1', source: 'src-1', pipeId: 42, teamId: 'team-1' })).toEqual({
			projectId: 'proj-1',
			source: 'src-1',
			pipeId: 42,
			teamId: 'team-1',
		});
	});

	it('round-trips a token key', () => {
		expect(roundTrip({ token: 'tk_abc' })).toEqual({ token: 'tk_abc' });
	});

	it('round-trips ids containing the former delimiters', () => {
		// '@' and '.' are free text in ids — a delimiter-joined encoding
		// decoded 'chat@legacy' as source 'chat' + teamId 'legacy', silently
		// rewriting the subscription scope on reconnect.
		expect(roundTrip({ projectId: 'proj.dotted', source: 'chat@legacy' })).toEqual({ projectId: 'proj.dotted', source: 'chat@legacy' });
		expect(roundTrip({ projectId: 'proj-1', source: 'a.b@c', pipeId: 7, teamId: 'team@x' })).toEqual({
			projectId: 'proj-1',
			source: 'a.b@c',
			pipeId: 7,
			teamId: 'team@x',
		});
	});

	it('dev and team keys of the same project/source are distinct entries', () => {
		const proto = RocketRideClient.prototype as unknown as { _monitorKeyToString(key: MonitorKey): string };
		const dev = proto._monitorKeyToString({ projectId: 'proj-1', source: 'src-1' });
		const team = proto._monitorKeyToString({ projectId: 'proj-1', source: 'src-1', teamId: 'team-1' });
		expect(dev).not.toEqual(team);
	});

	it('sends teamId on the wire only when present', async () => {
		const { client, calls } = makeClientShell();
		await client.addMonitor({ projectId: 'proj-1', source: 'src-1', teamId: 'team-1' }, ['all']);
		await client.addMonitor({ projectId: 'proj-1', source: 'src-1' }, ['all']);
		expect((calls[0].args as Record<string, unknown>).teamId).toBe('team-1');
		expect('teamId' in (calls[1].args as Record<string, unknown>)).toBe(false);
	});

	it('reconnect resubscribe keeps the team scope', async () => {
		const { client, calls } = makeClientShell();
		await client.addMonitor({ projectId: 'proj-1', source: 'src-1', teamId: 'team-1' }, ['summary']);
		calls.length = 0;
		await (client as unknown as { _resubscribeAllMonitors: (operation: unknown) => Promise<void> })
			._resubscribeAllMonitors(makeCurrentOperation(client));
		expect(calls).toHaveLength(1);
		expect((calls[0].args as Record<string, unknown>).teamId).toBe('team-1');
	});

	it('removeMonitor with the same team-scoped key releases the subscription', async () => {
		const { client, calls } = makeClientShell();
		const key: MonitorKey = { projectId: 'proj-1', source: 'src-1', teamId: 'team-1' };
		await client.addMonitor(key, ['all']);
		await client.removeMonitor(key, ['all']);
		// Second call is the empty-types unsubscribe for the SAME scoped key.
		expect(calls).toHaveLength(2);
		expect((calls[1].args as Record<string, unknown>).teamId).toBe('team-1');
		expect((calls[1].args as Record<string, unknown>).types).toEqual([]);
	});

	it("a team's bare id and its audience spelling are ONE entry: the holder that lets go first does not unsubscribe the other", async () => {
		const { client, calls } = makeClientShell();
		// A host's monitor names the team by its bare id; a DVR session names the same team by its audience
		await client.addMonitor({ projectId: 'proj-1', source: 'src-1', teamId: 't1' }, ['summary']);
		await client.addMonitor({ projectId: 'proj-1', source: 'src-1', teamId: '=team/t1' }, ['all']);
		// The server keeps one subscription for both: it is sent both holders' types
		expect((calls[1].args as Record<string, unknown>).types).toEqual(['summary', 'all']);
		// The session lets go: the host's types stay subscribed, and no empty list is sent
		await client.removeMonitor({ projectId: 'proj-1', source: 'src-1', teamId: '=team/t1' }, ['all']);
		expect((calls[2].args as Record<string, unknown>).types).toEqual(['summary']);
	});

	it('a listener registered twice is two registrations: a disposer removes its own, once', () => {
		const { client } = makeClientShell();
		const entries = new Set<() => void>();
		(client as unknown as { _connectSubscribers: Set<() => void> })._connectSubscribers = entries;
		let heard = 0;
		const listener = (): void => {
			heard += 1;
		};
		// Both registrations live at once: the same function is heard twice
		const first = client.subscribeConnected(listener);
		const second = client.subscribeConnected(listener);
		for (const entry of [...entries]) entry();
		expect(heard).toBe(2);
		// The first disposer, twice: it removes its own registration and never the other
		first();
		first();
		heard = 0;
		for (const entry of [...entries]) entry();
		expect(heard).toBe(1);
		second();
		expect(entries.size).toBe(0);
	});

	it('a connection listener that ends the login ends the publication: no later listener is told', async () => {
		const { client } = makeClientShell();
		const internals = client as unknown as { _connectSubscribers: Set<() => void>; _lifecycleOperation: unknown; _publishConnected(operation: unknown): Promise<void> };
		internals._connectSubscribers = new Set();
		const operation = makeCurrentOperation(client);
		const heard: string[] = [];
		client.subscribeConnected(() => {
			heard.push('first');
			// What a disconnect() from inside the listener does to the login under way
			internals._lifecycleOperation = null;
		});
		client.subscribeConnected(() => heard.push('second'));
		await expect(internals._publishConnected(operation)).rejects.toThrow();
		expect(heard).toEqual(['first']);
	});

	it("a listener that disconnects during the connect does not give the caller a disconnect with no connect before it", async () => {
		const { client } = makeClientShell();
		const internals = client as unknown as { _connectSubscribers: Set<() => void>; _publishConnected(operation: unknown): Promise<void>; _claimDisconnectedPublication(operation: unknown): boolean };
		internals._connectSubscribers = new Set();
		const operation = makeCurrentOperation(client);
		let claimed: boolean | undefined;
		// What disconnect() asks first: may the caller be told of the disconnect?
		client.subscribeConnected(() => {
			claimed = internals._claimDisconnectedPublication(operation);
		});
		await internals._publishConnected(operation).catch(() => undefined);
		expect(claimed).toBe(false);
	});

	it('addMonitor and removeMonitor with an empty types list do not leak entries or send RPCs', async () => {
		const { client, calls } = makeClientShell();
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_monitorAdds: Map<string, Map<string, number[]>>;
		};
		const key = { projectId: 'proj-empty', source: 'webhook_1' };

		await client.addMonitor(key, []);
		expect(internals._monitorKeys.size).toBe(0);
		expect(internals._monitorAdds.size).toBe(0);
		expect(calls).toHaveLength(0);

		// Active key: empty add/remove is also a no-op with no redundant RPC
		await client.addMonitor(key, ['summary']);
		calls.length = 0;
		await client.addMonitor(key, []);
		await client.removeMonitor(key, []);
		expect(calls).toHaveLength(0);
		expect(internals._monitorKeys.size).toBe(1);
	});

	it('setEvents keeps monitor refcounts in sync so addMonitor does not resurrect cleared types', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as { _monitorKeys: Map<string, Map<string, number>> };

		await client.addMonitor({ token: tok }, ['summary', 'task']);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? [])).toEqual(['summary', 'task']);

		await client.setEvents(tok, []);
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);

		await client.addMonitor({ token: tok }, ['detail']);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? [])).toEqual(['detail']);
		expect(calls[calls.length - 1]).toEqual({ args: { types: ['detail'] }, opts: { token: tok } });

		await client.setEvents(tok, ['summary', 'summary']);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);

		await client.removeMonitor({ token: tok }, ['summary']);
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		expect(calls[calls.length - 1]).toEqual({ args: { types: [] }, opts: { token: tok } });
	});

	it('setEvents in flight does not clobber concurrent addMonitor or clearAllMonitors', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			call: (cmd: string, args?: unknown, opts?: unknown) => Promise<void>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		const resolvers: Array<() => void> = [];
		const defer = (args: unknown, opts: unknown) =>
			new Promise<void>((resolve) => {
				calls.push({ args, opts });
				resolvers.push(resolve);
			});
		internals.call = (_cmd, args, opts) => defer(args, opts);
		internals._callMonitor = (args, token) => defer(args, token === undefined ? undefined : { token });

		// 1. setEvents([]) overlaps addMonitor(['detail']): addMonitor wins
		const p1 = client.setEvents(tok, []);
		const p2 = client.addMonitor({ token: tok }, ['detail']);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? [])).toEqual(['detail']);
		while (resolvers.length > 0) {
			resolvers.shift()!();
			await Promise.resolve();
		}
		await Promise.all([p1, p2]);
		while (resolvers.length > 0) {
			resolvers.shift()!();
			await Promise.resolve();
		}
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? [])).toEqual(['detail']);
		expect(calls[calls.length - 1]).toEqual({ args: { types: ['detail'] }, opts: { token: tok } });

		// 2. clearAllMonitors() while setEvents(['summary']) is in flight keeps key cleared
		const p3 = client.setEvents(tok, ['summary']);
		const p4 = client.clearAllMonitors();
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		while (resolvers.length > 0) {
			resolvers.shift()!();
			await Promise.resolve();
		}
		await Promise.all([p3, p4]);
		while (resolvers.length > 0) {
			resolvers.shift()!();
			await Promise.resolve();
		}
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
	});

	it('ref-counts monitor event types case-insensitively across addMonitor and removeMonitor', async () => {
		const { client, calls } = makeClientShell();
		const key = { projectId: 'proj-1', source: 'src-1' };

		await client.addMonitor(key, ['TASK']);
		await client.removeMonitor(key, ['task']);
		expect((calls[0].args as Record<string, unknown>).types).toEqual(['task']);
		expect((calls[1].args as Record<string, unknown>).types).toEqual([]);

		await client.addMonitor(key, ['SUMMARY']);
		await client.addMonitor(key, ['summary']);
		expect((calls[3].args as Record<string, unknown>).types).toEqual(['summary']);
		await client.removeMonitor(key, ['Summary']);
		expect((calls[4].args as Record<string, unknown>).types).toEqual(['summary']);
		await client.removeMonitor(key, ['SUMMARY']);
		expect((calls[5].args as Record<string, unknown>).types).toEqual([]);
	});

	it('addMonitor rejects unknown monitor keys with camelCase hints', async () => {
		const { client, calls } = makeClientShell();
		await expect(
			client.addMonitor({ projectId: 'p', source: 's', team_id: 't' } as unknown as MonitorKey, ['summary'])
		).rejects.toThrow(/team_id.*teamId/);
		await expect(
			client.addMonitor({ token: '=control/abc', extra: 'x' } as unknown as MonitorKey, ['summary'])
		).rejects.toThrow(/Unknown monitor key "extra"/);
		expect(calls).toEqual([]);
	});

	it('setEvents normalizes event types case-insensitively and restores the accepted set on refusal', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};

		// Uppercase setEvents normalizes before dedup so removeMonitor unsubscribes cleanly
		await client.setEvents(tok, ['SUMMARY', 'summary']);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		expect(calls[calls.length - 1]).toEqual({ args: { types: ['summary'] }, opts: { token: tok } });

		await client.removeMonitor({ token: tok }, ['summary']);
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		expect(calls[calls.length - 1]).toEqual({ args: { types: [] }, opts: { token: tok } });

		// Refused setEvents puts back the accepted ['summary']: the server still holds it, so nothing more goes
		await client.addMonitor({ token: tok }, ['summary']);
		calls.length = 0;
		const origCallMonitor = internals._callMonitor;
		internals._callMonitor = async (args, token) => {
			calls.push({ args, opts: token === undefined ? undefined : { token } });
			if (((args as { types?: string[] })?.types ?? []).includes('ops')) {
				throw new Error('ops not allowed on control token');
			}
		};
		await expect(client.setEvents(tok, ['OPS'])).rejects.toThrow('ops not allowed');
		await new Promise((r) => setTimeout(r, 0));
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		expect(calls).toEqual([{ args: { types: ['ops'] }, opts: { token: tok } }]);

		// The put-back reference is the landed add's own: a remove gives it up and unsubscribes
		await client.removeMonitor({ token: tok }, ['summary']);
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		expect(calls[calls.length - 1]).toEqual({ args: { types: [] }, opts: { token: tok } });

		// Refused setEvents with concurrent addMonitor drops only setEvents's types and keeps ['flow']
		const resolvers: Array<() => void> = [];
		const rejectors: Array<(err: Error) => void> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				resolvers.push(resolve);
				rejectors.push(reject);
			});
		calls.length = 0;
		const pBad = client.setEvents(tok, ['ops']);
		const pAdd = client.addMonitor({ token: tok }, ['flow']);
		rejectors[0](new Error('ops refused'));
		resolvers[1]();
		await expect(pBad).rejects.toThrow('ops refused');
		await pAdd;
		while (resolvers.length > 2) {
			resolvers.pop()!();
			await Promise.resolve();
		}
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? [])).toEqual(['flow']);

		// clearAllMonitors while setEvents fails keeps the key cleared
		let rejectBad!: (err: Error) => void;
		internals._callMonitor = (args, token) => {
			if (((args as { types?: string[] })?.types ?? []).includes('ops')) {
				return new Promise<void>((_r, reject) => {
					rejectBad = reject;
				});
			}
			return origCallMonitor(args, token);
		};
		const pBad2 = client.setEvents(tok, ['ops']);
		const pClear = client.clearAllMonitors();
		rejectBad(new Error('ops refused'));
		await expect(pBad2).rejects.toThrow('ops refused');
		await pClear;
		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
	});

	it('two overlapping refused setEvents keep the subscription accepted before them', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		await client.addMonitor({ token: tok }, ['summary']);
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});
		calls.length = 0;

		const r1 = client.setEvents(tok, ['ops']);
		const r2 = client.setEvents(tok, ['ops']);
		// One replacement at a time: the second waits for the first
		expect(settle.length).toBe(1);
		settle[0].reject(new Error('ops refused'));
		await expect(r1).rejects.toThrow('ops refused');
		await new Promise((r) => setTimeout(r, 0));
		expect(settle.length).toBe(2);
		settle[1].reject(new Error('ops refused'));
		await expect(r2).rejects.toThrow('ops refused');
		for (let i = 0; i < 20; i++) {
			for (const s of settle.splice(0)) s.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		expect(calls).not.toContainEqual({ args: { types: [] }, opts: { token: tok } });
	});

	it('a remove that consumed a refused add is not undone by a refused setEvents', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		await client.addMonitor({ token: tok }, ['summary']); // A, accepted
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const r = client.setEvents(tok, ['flow']); // R, pending
		const c = client.addMonitor({ token: tok }, ['summary']); // C, pending
		const rm = client.removeMonitor({ token: tok }, ['summary']); // consumes C
		settle[2].resolve();
		await rm;
		settle[1].reject(new Error('summary refused'));
		await expect(c).rejects.toThrow('summary refused');
		settle[0].reject(new Error('flow refused'));
		await expect(r).rejects.toThrow('flow refused');
		for (let i = 0; i < 20; i++) {
			for (const s of settle.splice(0)) s.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		expect(internals._monitorKeys.get(`t:${tok}`)?.has('summary') ?? false).toBe(false);
		expect((calls[calls.length - 1].args as { types: string[] }).types).not.toContain('summary');
	});

	it('a remove of an accepted add made during a refused setEvents keeps the found subscription', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		await client.addMonitor({ token: tok }, ['summary']); // A, accepted
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const r = client.setEvents(tok, ['flow']); // R, pending
		const c = client.addMonitor({ token: tok }, ['summary']); // C
		settle[1].resolve();
		await c; // C accepted
		const rm = client.removeMonitor({ token: tok }, ['summary']); // gives up C's reference
		settle[2].resolve();
		await rm;
		settle[0].reject(new Error('flow refused'));
		await expect(r).rejects.toThrow('flow refused');
		for (let i = 0; i < 20; i++) {
			for (const s of settle.splice(0)) s.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		// One of A and C stands: the remove took one, and R took nothing of either
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		expect((calls[calls.length - 1].args as { types: string[] }).types).toEqual(['summary']);
	});

	it.each([true, false])('a remove of a pending add follows that add once a setEvents is refused (accepted: %s)', async (cAccepted) => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		await client.addMonitor({ token: tok }, ['summary']); // A, accepted
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const r = client.setEvents(tok, ['flow']); // R, pending
		const c = client.addMonitor({ token: tok }, ['summary']); // C, pending
		const rm = client.removeMonitor({ token: tok }, ['summary']); // gives up C's reference
		settle[2].resolve();
		await rm;
		settle[0].reject(new Error('flow refused'));
		await expect(r).rejects.toThrow('flow refused');
		if (cAccepted) {
			settle[1].resolve();
			await c;
		} else {
			settle[1].reject(new Error('summary refused'));
			await expect(c).rejects.toThrow('summary refused');
		}
		for (let i = 0; i < 20; i++) {
			for (const s of settle.splice(0)) s.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		if (cAccepted) expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		else expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
	});

	it('an add in flight when setEvents began and refused meanwhile does not come back', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		await client.addMonitor({ token: tok }, ['flow']); // accepted
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const s = client.addMonitor({ token: tok }, ['summary']); // S, pending
		const r = client.setEvents(tok, ['status']); // R, pending
		await new Promise((r) => setTimeout(r, 0));
		expect(settle.length).toBe(2);
		settle[0].reject(new Error('summary refused'));
		await expect(s).rejects.toThrow('summary refused');
		settle[1].reject(new Error('status refused'));
		await expect(r).rejects.toThrow('status refused');
		for (let i = 0; i < 20; i++) {
			for (const p of settle.splice(0)) p.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['flow', 1]]);
		expect((calls[calls.length - 1].args as { types: string[] }).types).toEqual(['flow']);
	});

	it('an add in flight when setEvents began and accepted meanwhile keeps its landed mark', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const b = client.addMonitor({ token: tok }, ['summary']); // B, pending
		const c = client.addMonitor({ token: tok }, ['summary']); // C, pending
		const r = client.setEvents(tok, ['status']); // R, pending
		await new Promise((r) => setTimeout(r, 0));
		expect(settle.length).toBe(3);
		settle[1].resolve();
		await c; // C accepted
		settle[2].reject(new Error('status refused'));
		await expect(r).rejects.toThrow('status refused');
		// C landed, so the remove gives up C's reference, not B's
		const before = settle.length;
		const rm = client.removeMonitor({ token: tok }, ['summary']);
		await new Promise((r) => setTimeout(r, 0));
		for (const p of settle.slice(before)) p.resolve();
		await rm;
		settle[0].reject(new Error('summary refused'));
		await expect(b).rejects.toThrow('summary refused');
		for (let i = 0; i < 20; i++) {
			for (const p of settle.splice(0)) p.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		expect((calls[calls.length - 1].args as { types: string[] }).types).toEqual([]);
	});

	it('a remove while setEvents is in flight takes an add that landed meanwhile', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				settle.push({ resolve, reject });
			});

		const b = client.addMonitor({ token: tok }, ['summary']); // B, pending
		const c = client.addMonitor({ token: tok }, ['summary']); // C, pending
		const r = client.setEvents(tok, ['status']); // R, pending
		await new Promise((r) => setTimeout(r, 0));
		expect(settle.length).toBe(3);
		settle[1].resolve();
		await c; // C accepted
		// A remove while R is in flight: replayed on R's refusal, it must take C's reference, not B's
		const before = settle.length;
		const rm = client.removeMonitor({ token: tok }, ['summary']);
		await new Promise((r) => setTimeout(r, 0));
		for (const p of settle.slice(before)) p.resolve();
		await rm;
		settle[2].reject(new Error('status refused'));
		await expect(r).rejects.toThrow('status refused');
		settle[0].reject(new Error('summary refused'));
		await expect(b).rejects.toThrow('summary refused');
		for (let i = 0; i < 20; i++) {
			for (const p of settle.splice(0)) p.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}

		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		expect((calls[calls.length - 1].args as { types: string[] }).types).toEqual([]);
	});

	it('setEvents drops its key turn and journal once no replacement runs or waits', async () => {
		const { client } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_setEventsTails: Map<string, Promise<void>>;
			_setEventsJournals: Map<string, unknown>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};
		const origCallMonitor = internals._callMonitor;
		await client.setEvents(tok, ['summary']);
		await new Promise((r) => setTimeout(r, 0));
		expect(internals._setEventsTails.size).toBe(0);
		expect(internals._setEventsJournals.size).toBe(0);

		const settle: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];
		internals._callMonitor = () =>
			new Promise<void>((resolve, reject) => {
				settle.push({ resolve, reject });
			});
		const r1 = client.setEvents(tok, ['flow']);
		const r2 = client.setEvents(tok, ['ops']);
		settle[0].reject(new Error('flow refused'));
		await expect(r1).rejects.toThrow('flow refused');
		// The second still waits its turn, so the key's tail stays
		expect(internals._setEventsTails.size).toBe(1);
		await new Promise((r) => setTimeout(r, 0));
		settle[1].resolve();
		await r2;
		for (let i = 0; i < 20; i++) {
			for (const s of settle.splice(0)) s.resolve();
			await new Promise((r) => setTimeout(r, 0));
		}
		expect(internals._setEventsTails.size).toBe(0);
		expect(internals._setEventsJournals.size).toBe(0);

		// Many tokens leave nothing behind
		internals._callMonitor = origCallMonitor;
		for (let n = 0; n < 50; n++) await client.setEvents(`=control/${n.toString(16).padStart(32, '0')}`, ['summary']);
		await new Promise((r) => setTimeout(r, 0));
		expect(internals._setEventsTails.size).toBe(0);
		expect(internals._setEventsJournals.size).toBe(0);
	});

	it('setEvents leaves registry for replay when monitor requests cannot go out yet', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_monitorSessionLive: boolean;
		};
		internals._monitorSessionLive = false;

		await client.setEvents(tok, ['SUMMARY']);
		expect(calls).toEqual([]);
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
	});
});
