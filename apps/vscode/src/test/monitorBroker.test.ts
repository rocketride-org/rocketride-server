// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The webviews' monitor broker: every subscribe reaches the engine, so a
 * realm that subscribes second is answered too, while the client still holds
 * one reference per type whatever the number of realms.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { MonitorBroker, monitorKeyString } from '../providers/toolhost/monitorBroker';
import type { IMonitorClient, MonitorKey } from '../providers/toolhost/monitorBroker';

const DASHBOARD: MonitorKey = { token: '*' };

/**
 * A client that counts references as the SDK does, and records every time the
 * engine is sent a key's types (each of those is answered with a snapshot).
 */
function fakeClient(): IMonitorClient & { refs: Map<string, number>; sends: string[][]; calls: string[]; refuse: boolean } {
	const refs = new Map<string, number>();
	const sends: string[][] = [];
	const calls: string[] = [];
	const client = {
		refs,
		sends,
		calls,
		refuse: false,
		async addMonitor(_key: MonitorKey, types: string[]): Promise<void> {
			calls.push(`add ${types.join(',')}`);
			if (client.refuse) throw new Error('permission denied');
			for (const t of types) refs.set(t, (refs.get(t) ?? 0) + 1);
			// The SDK sends the merged set on every add
			sends.push([...refs.keys()].sort());
		},
		async removeMonitor(_key: MonitorKey, types: string[]): Promise<void> {
			calls.push(`remove ${types.join(',')}`);
			let gone = false;
			for (const t of types) {
				const n = (refs.get(t) ?? 0) - 1;
				if (n <= 0) {
					refs.delete(t);
					gone = true;
				} else refs.set(t, n);
			}
			// The engine hears of a remove only when a type's last reference went
			if (gone) sends.push([...refs.keys()].sort());
		},
	};
	return client;
}

test('the second realm to subscribe is answered by the engine as the first was', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);

	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	assert.equal(client.sends.length, 1);

	// The Server Monitor's page opens after its sidebar: a realm of its own, the same subscription
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });

	assert.equal(client.sends.length, 2);
	assert.deepEqual(client.sends[1], ['dashboard']);
	// And the client still holds one reference, not one per realm
	assert.equal(client.refs.get('dashboard'), 1);
	assert.deepEqual(client.calls, ['add dashboard', 'add dashboard', 'remove dashboard']);
});

test('a page that asks again for a snapshot it lost is answered', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });

	// The same realm subscribes again, as the engine map does after a gap
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });

	assert.equal(client.sends.length, 3);
	assert.equal(client.refs.get('dashboard'), 1);
});

test('the engine keeps the subscription until the last realm gives it back', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	const sends = client.sends.length;

	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });
	assert.equal(client.refs.get('dashboard'), 1);
	assert.equal(client.sends.length, sends);

	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });
	assert.equal(client.refs.size, 0);
	assert.equal(client.sends.length, sends + 1);

	// One more than was taken changes nothing
	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });
	assert.equal(client.refs.size, 0);
});

test('a subscribe that adds a type sends the merged set and keeps one reference of each', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });

	await broker.add({ key: DASHBOARD, types: ['dashboard', 'task'] });

	assert.deepEqual(client.sends[client.sends.length - 1], ['dashboard', 'task']);
	assert.deepEqual([...client.refs], [['dashboard', 1], ['task', 1]]);
});

test('a refused subscribe holds nothing, so the next one reaches the engine as a first', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);

	client.refuse = true;
	await assert.rejects(broker.add({ key: DASHBOARD, types: ['dashboard'] }), /permission denied/);
	// A second realm refused while the first holds the type: only its own reference goes
	client.refuse = false;
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	client.refuse = true;
	await assert.rejects(broker.add({ key: DASHBOARD, types: ['dashboard'] }), /permission denied/);
	client.refuse = false;

	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });
	assert.equal(client.refs.size, 0);
});

test('an unsubscribe while the subscribe of another realm is refused leaves no reference with the client', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);
	// Realm A holds the subscription
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });

	// Realm B's subscribe is on its way to the engine, which has not answered
	let refuseB: (err: Error) => void = () => undefined;
	const answered = new Promise<void>((_resolve, reject) => {
		refuseB = reject;
	});
	const add = client.addMonitor.bind(client);
	client.addMonitor = async (key, types) => {
		client.calls.push(`add ${types.join(',')} (waiting)`);
		// The SDK takes the references back when the engine refuses
		await answered;
		await add(key, types);
	};
	const subscribeB = broker.add({ key: DASHBOARD, types: ['dashboard'] });
	// Realm A unsubscribes meanwhile
	const unsubscribeA = broker.remove({ key: DASHBOARD, types: ['dashboard'] });

	refuseB(new Error('permission denied'));
	await assert.rejects(subscribeB, /permission denied/);
	await unsubscribeA;

	// Nobody holds the subscription: neither registry keeps a reference
	assert.equal(client.refs.size, 0);
	client.addMonitor = add;
	client.calls.length = 0;
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	// And the next subscribe is a first one again: its reference stays with the client
	assert.deepEqual(client.calls, ['add dashboard']);
	assert.equal(client.refs.get('dashboard'), 1);
});

test('subscribes and unsubscribes of one key run in the order they were asked for', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);

	// Not awaited one by one: three realms act on the key at once
	await Promise.all([broker.add({ key: DASHBOARD, types: ['dashboard'] }), broker.add({ key: DASHBOARD, types: ['dashboard'] }), broker.remove({ key: DASHBOARD, types: ['dashboard'] }), broker.remove({ key: DASHBOARD, types: ['dashboard'] })]);

	assert.deepEqual(client.calls, ['add dashboard', 'add dashboard', 'remove dashboard', 'remove dashboard']);
	assert.equal(client.refs.size, 0);
});

test('a type named twice in one call is one reference, given back by one unsubscribe', async () => {
	const client = fakeClient();
	const broker = new MonitorBroker(() => client, () => undefined);

	await broker.add({ key: DASHBOARD, types: ['dashboard', 'dashboard'] });
	assert.equal(client.refs.get('dashboard'), 1);
	// A second realm, naming it twice as well, while the first holds it
	await broker.add({ key: DASHBOARD, types: ['dashboard', 'dashboard'] });
	assert.equal(client.refs.get('dashboard'), 1);

	await broker.remove({ key: DASHBOARD, types: ['dashboard', 'dashboard'] });
	assert.equal(client.refs.get('dashboard'), 1);
	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });

	// Nobody holds the subscription, and neither registry keeps a reference
	assert.equal(client.refs.size, 0);
	client.calls.length = 0;
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	assert.deepEqual(client.calls, ['add dashboard']);
});

test('a reconnect replays each key once with its merged types', async () => {
	const client = fakeClient();
	const errors: string[] = [];
	const broker = new MonitorBroker(() => client, (message) => errors.push(message));
	const project: MonitorKey = { projectId: 'p1', source: 'chat_1' };
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	await broker.add({ key: project, types: ['task', 'summary'] });
	client.calls.length = 0;

	await broker.resubscribe();

	assert.deepEqual(client.calls, ['add dashboard', 'add task,summary']);
	assert.deepEqual(errors, []);

	client.refuse = true;
	await broker.resubscribe();
	assert.equal(errors.length, 2);
	assert.match(errors[0], /monitor resubscribe failed for t:\*: permission denied/);
});

test('with no connection a subscribe is counted and sends nothing', async () => {
	const broker = new MonitorBroker(() => undefined, () => undefined);
	await broker.add({ key: DASHBOARD, types: ['dashboard'] });
	await broker.remove({ key: DASHBOARD, types: ['dashboard'] });
});

test('each distinct key has its own registry string', () => {
	assert.equal(monitorKeyString({ token: '*' }), 't:*');
	assert.equal(monitorKeyString({ projectId: 'p1', source: 's' }), 'p::p1:s::');
	assert.notEqual(monitorKeyString({ projectId: 'p1', source: 's', runKind: 'dev' }), monitorKeyString({ projectId: 'p1', source: 's', runKind: 'deploy' }));
});
