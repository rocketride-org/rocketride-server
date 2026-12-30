// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MonitorBroker — the webviews' monitor subscriptions, merged onto the
 * extension's one engine connection.
 *
 * Every webview is a realm of its own with no socket; its `client.addMonitor`
 * and `client.removeMonitor` arrive here. The broker counts the references
 * per key and type across realms, so the engine holds ONE subscription for a
 * type however many realms asked for it, and loses it only when the last one
 * gives it back.
 *
 * A subscribe is also a QUESTION: the engine answers one with the state it
 * has now (a wildcard DASHBOARD subscription is answered with the whole
 * engine map, and a page asks again the same way when it lost an update).
 * So every subscribe reaches the engine, not only a type's first: a realm
 * that subscribes second is answered too. A browser page gets that from the
 * client itself, which sends the merged set on every call. Before this, the
 * second realm to open (the Server Monitor's page, after its sidebar) waited
 * for an engine map that was never sent.
 *
 * No `vscode` import: the broker is constructed with the one thing it needs,
 * the current client, so it runs under the unit tests.
 */

/** A monitor key as the SDK takes it (token- or project-scoped). */
export type MonitorKey = { token: string } | { projectId: string; source: string; teamId?: string; pipeId?: number; runKind?: 'dev' | 'deploy' };

/** The part of the SDK client the broker subscribes on. */
export interface IMonitorClient {
	/** Takes one reference per type and sends the key's merged types to the engine. */
	addMonitor(key: MonitorKey, types: string[]): Promise<void>;
	/** Gives one reference per type back; the engine hears only of a type whose last reference went. */
	removeMonitor(key: MonitorKey, types: string[]): Promise<void>;
}

/**
 * The registry string of a monitor key.
 *
 * @param key - The key.
 * @returns One string per distinct key.
 */
export function monitorKeyString(key: MonitorKey): string {
	return 'token' in key ? `t:${key.token}` : `p:${key.teamId ?? ''}:${key.projectId}:${key.source}:${key.pipeId ?? ''}:${key.runKind ?? ''}`;
}

/** Cross-realm monitor references on one engine connection. */
export class MonitorBroker {
	/** References held: keyString -> type -> count. */
	private counts = new Map<string, Map<string, number>>();
	/** The parsed key behind each keyString (for the SDK calls and the replay). */
	private keys = new Map<string, MonitorKey>();

	/**
	 * @param getClient - The connection's current client, or undefined when there is none.
	 * @param reportError - Told of a replay that failed.
	 */
	constructor(
		private readonly getClient: () => IMonitorClient | undefined,
		private readonly reportError: (message: string) => void
	) {}

	/**
	 * One realm subscribes. The engine is asked every time: a type nobody held
	 * is taken, and the types already held are sent again so the engine
	 * answers this subscriber as it answered the first.
	 *
	 * @param params - The key and the types.
	 * @throws What the engine refused with; the references of this call are then not held.
	 */
	async add({ key, types }: { key: MonitorKey; types: string[] }): Promise<void> {
		const ks = monitorKeyString(key);
		const counts = this.counts.get(ks) ?? new Map<string, number>();
		const fresh: string[] = [];
		for (const t of types) {
			const n = counts.get(t) ?? 0;
			counts.set(t, n + 1);
			if (n === 0) fresh.push(t);
		}
		this.counts.set(ks, counts);
		this.keys.set(ks, key);
		const client = this.getClient();
		if (!client || types.length === 0) return;
		const held = types.filter((t) => !fresh.includes(t));
		try {
			// The client sends the key's merged types on every add, which is
			// what makes the engine answer. A type's first reference stays
			// with the client; a type already held is taken and given
			// straight back, so the client holds one reference per type
			// whatever the number of realms.
			await client.addMonitor(key, types);
		} catch (err) {
			// Refused: this call holds nothing, so a retry reaches the engine again
			for (const t of types) {
				const n = counts.get(t) ?? 1;
				if (n <= 1) counts.delete(t);
				else counts.set(t, n - 1);
			}
			if (counts.size === 0) {
				this.counts.delete(ks);
				this.keys.delete(ks);
			}
			throw err;
		}
		if (held.length > 0) {
			await client.removeMonitor(key, held).catch(() => {
				/* the connection may be gone, and the engine's side with it */
			});
		}
	}

	/**
	 * One realm unsubscribes. Only a type's last reference reaches the engine.
	 *
	 * @param params - The key and the types.
	 */
	async remove({ key, types }: { key: MonitorKey; types: string[] }): Promise<void> {
		const ks = monitorKeyString(key);
		const counts = this.counts.get(ks);
		if (!counts) return;
		const dead: string[] = [];
		for (const t of types) {
			const n = counts.get(t) ?? 0;
			if (n <= 1) {
				counts.delete(t);
				if (n === 1) dead.push(t);
			} else {
				counts.set(t, n - 1);
			}
		}
		if (counts.size === 0) {
			this.counts.delete(ks);
			this.keys.delete(ks);
		}
		if (dead.length > 0) {
			await this.getClient()
				?.removeMonitor(key, dead)
				.catch(() => {
					/* the connection may be gone, and the engine's side with it */
				});
		}
	}

	/** One merged subscribe per key after a reconnect (the engine's side is per connection). */
	async resubscribe(): Promise<void> {
		for (const [ks, counts] of this.counts) {
			const key = this.keys.get(ks);
			if (!key || counts.size === 0) continue;
			try {
				await this.getClient()?.addMonitor(key, [...counts.keys()]);
			} catch (err) {
				this.reportError(`[BusHost] monitor resubscribe failed for ${ks}: ${err instanceof Error ? err.message : String(err)}`);
			}
		}
	}

	/** Forget every reference (the host is going away). */
	clear(): void {
		this.counts.clear();
		this.keys.clear();
	}
}
