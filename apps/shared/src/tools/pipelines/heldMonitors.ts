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
 * A subscription counts as held from the moment it is asked for (the server
 * may have recorded it before a failure answers), and stops counting when
 * its request fails.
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
	/** Asks for every subscription not held; one whose request fails is not held, and is asked for again next time. */
	add(client: IMonitorClient<K>): void;
	/** Removes every subscription held. */
	release(client: IMonitorClient<K>): void;
}

/**
 * The subscriptions a view wants, none held yet.
 *
 * @param wanted - The subscriptions, in the order they are asked for.
 * @returns Their holder.
 */
export function heldMonitors<K>(wanted: readonly IWantedMonitor<K>[]): IHeldMonitors<K> {
	const held = wanted.map(() => false);
	return {
		add(client) {
			wanted.forEach((monitor, index) => {
				if (held[index]) return;
				held[index] = true;
				void client.addMonitor(monitor.key, monitor.types).catch(() => {
					held[index] = false;
				});
			});
		},
		release(client) {
			wanted.forEach((monitor, index) => {
				if (!held[index]) return;
				held[index] = false;
				void client.removeMonitor(monitor.key, monitor.types).catch(() => undefined);
			});
		},
	};
}
