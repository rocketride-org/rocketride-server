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
	(client as unknown as { _monitorReplaceEpoch: Map<string, number> })._monitorReplaceEpoch = new Map();
	(client as unknown as { _monitorClearEpoch: number })._monitorClearEpoch = 0;
	(client as unknown as { _monitorReplaceSnapshots: Set<unknown> })._monitorReplaceSnapshots = new Set();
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

	it('setEvents normalizes event types case-insensitively and preserves accepted refs on refusal', async () => {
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

		// Refused setEvents preserves previously accepted subscription without sending unsubscribe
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
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		expect(calls).toEqual([{ args: { types: ['ops'] }, opts: { token: tok } }]);

		// Refused setEvents with concurrent addMonitor preserves both prior and new refs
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
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? []).sort()).toEqual(['flow', 'summary']);

		// clearAllMonitors while setEvents fails must not resurrect prior refs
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

	it('setEvents rollback excludes snapshotted pending addMonitor owners that already failed', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};

		// Accepted summary subscription
		await client.addMonitor({ token: tok }, ['summary']);
		calls.length = 0;

		const resolvers: Array<() => void> = [];
		const rejectors: Array<(err: Error) => void> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				resolvers.push(resolve);
				rejectors.push(reject);
			});

		// Pending addMonitor(['flow']) followed by setEvents(['output'])
		const pAdd = client.addMonitor({ token: tok }, ['flow']);
		const pSet = client.setEvents(tok, ['output']);

		// addMonitor fails FIRST while hidden by setEvents's snapshot; setEvents fails SECOND
		rejectors[0](new Error('flow timed out'));
		await expect(pAdd).rejects.toThrow('flow timed out');
		rejectors[1](new Error('output timed out'));
		await expect(pSet).rejects.toThrow('output timed out');

		// Drain any reconciliation resync
		while (resolvers.length > 2) {
			resolvers.pop()!();
			await Promise.resolve();
		}

		// Accepted 'summary' survives; failed 'flow' is NOT restored and not requested by resync
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.entries() ?? [])).toEqual([['summary', 1]]);
		const resyncCalls = calls.slice(2);
		for (const call of resyncCalls) {
			expect((call.args as { types: string[] }).types).toEqual(['summary']);
		}

		// Now verify the complementary case: a snapshotted pending add that SUCCEEDS before setEvents fails is preserved
		calls.length = 0;
		resolvers.length = 0;
		rejectors.length = 0;
		const pAddOk = client.addMonitor({ token: tok }, ['detail']);
		const pSetFail = client.setEvents(tok, ['output']);
		resolvers[0]();
		await pAddOk;
		rejectors[1](new Error('output refused'));
		await expect(pSetFail).rejects.toThrow('output refused');
		while (resolvers.length > 2) {
			resolvers.pop()!();
			await Promise.resolve();
		}
		expect(Array.from(internals._monitorKeys.get(`t:${tok}`)?.keys() ?? []).sort()).toEqual(['detail', 'summary']);
	});

	it('removeMonitor during pending setEvents is not undone when setEvents fails', async () => {
		const { client, calls } = makeClientShell();
		const tok = '=control/0123456789abcdef0123456789abcdef';
		const internals = client as unknown as {
			_monitorKeys: Map<string, Map<string, number>>;
			_callMonitor: (args: unknown, token?: string) => Promise<void>;
		};

		await client.addMonitor({ token: tok }, ['summary']);
		calls.length = 0;

		const resolvers: Array<() => void> = [];
		const rejectors: Array<(err: Error) => void> = [];
		internals._callMonitor = (args, token) =>
			new Promise<void>((resolve, reject) => {
				calls.push({ args, opts: token === undefined ? undefined : { token } });
				resolvers.push(resolve);
				rejectors.push(reject);
			});

		const pSet = client.setEvents(tok, ['summary']);
		const pRemove = client.removeMonitor({ token: tok }, ['summary']);

		resolvers[1]();
		await pRemove;
		rejectors[0](new Error('setEvents refused'));
		await expect(pSet).rejects.toThrow('setEvents refused');

		while (resolvers.length > 2) {
			resolvers.pop()!();
			await Promise.resolve();
		}

		expect(internals._monitorKeys.has(`t:${tok}`)).toBe(false);
		for (const call of calls.slice(2)) {
			expect((call.args as { types: string[] }).types).toEqual([]);
		}
	});
});
