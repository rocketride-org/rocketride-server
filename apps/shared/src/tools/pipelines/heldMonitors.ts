// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The monitor subscriptions one view holds, each on its own account.
 *
 * A view that wants several subscriptions (the pipeline editor: the
 * project's sent runs, the person's published runs of it, the global task
 * and deploy channel) adds them together when it connects and removes them
 * when it goes. Each one is held or not by itself: one that the server
 * refused is asked for again at the next connection without a second
 * reference to those already held, and each one held is released, whatever
 * became of the others.
 *
 * A release takes back only what its own add took. An add still on its way
 * when the view goes is waited for: answered, its subscription is removed;
 * refused, nothing is removed, because the client or the broker that refused
 * it has already put its count back, and a remove sent then would take the
 * reference of another view that holds the same key.
 *
 * An add that fails is taken as refused. A webview's add that only ran out of
 * time on the bus, and that its host completes later, is not told apart from
 * one here (the bus reports both as a plain error): its reference stays with
 * the host until the connection ends.
 *
 * Pure (no shell import, no DOM): node:test covers it directly.
 */

/** One subscription: its key and the event types. */
export interface IWantedMonitor<K> {
	readonly key: K;
	readonly types: string[];
}

/** What of a client the subscriptions use. */
export interface IMonitorClient<K> {
	addMonitor(key: K, types: string[]): Promise<unknown>;
	removeMonitor(key: K, types: string[]): Promise<unknown>;
}

/** The subscriptions of one view. */
export interface IHeldMonitors<K> {
	/** Asks for every subscription neither held nor on its way; one whose request fails is not held, and is asked for again next time. */
	add(client: IMonitorClient<K>): void;
	/** Removes every subscription held, and each one still on its way once it is answered and only if it was taken. */
	release(client: IMonitorClient<K>): void;
}

/**
 * The subscriptions a view wants, none held yet.
 *
 * @param wanted - The subscriptions, in the order they are asked for.
 * @returns Their holder.
 */
export function heldMonitors<K>(wanted: readonly IWantedMonitor<K>[]): IHeldMonitors<K> {
	// Each subscription's add, as its outcome (true: taken): null while it is neither held nor on its way
	const asked: Array<Promise<boolean> | null> = wanted.map(() => null);
	return {
		add(client) {
			wanted.forEach((monitor, index) => {
				if (asked[index]) return;
				const taken = client.addMonitor(monitor.key, monitor.types).then(
					() => true,
					() => false
				);
				asked[index] = taken;
				// Refused: asked for again at the next connection, unless a release has taken it over since
				void taken.then((ok) => {
					if (!ok && asked[index] === taken) asked[index] = null;
				});
			});
		},
		release(client) {
			wanted.forEach((monitor, index) => {
				const taken = asked[index];
				if (!taken) return;
				asked[index] = null;
				// Only what this add took is given back, and only once the add has answered
				void taken.then((ok) => {
					if (ok) void client.removeMonitor(monitor.key, monitor.types).catch(() => undefined);
				});
			});
		},
	};
}
