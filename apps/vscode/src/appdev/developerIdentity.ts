// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DEVELOPER IDENTITY — the organization's developer id, as the New App wizard shows it
// =============================================================================
//
// vscode-free on purpose (unit-tested in src/test/developerIdentity.test.ts).
// The id is for the wizard's registry-name preview only: an app's files carry
// the slug, and the deploy door attaches whatever id the organization holds
// then. So nothing here decides what Create writes, and there is no default
// id: an organization without one resolves to ''. Nothing here registers an
// id either: an org admin does that on the developer-id gate RocketRide opens
// with, and the wizard only says so. The id comes from the account info
// captured at login (an OSS server's always carries 'rocketride', so OSS
// never reaches the lookup), then a live developer_status lookup. A FAILED
// lookup is different from "no id": the id is unknown, not absent, so the
// wizard says "not confirmed". The lookup is time-limited (STATUS_TIMEOUT_MS,
// far under the bus's 120 s request timeout) through the SDK's
// developerStatus({ timeout }): a silent server counts as a failed lookup and
// the client drops the pending request. A failed lookup is logged.
// Identities are stamped with a revision by IdentityFeed, which pushes only
// the newest build, so a slow, older refresh never overwrites a newer one.
// =============================================================================

import type { NewAppIdentity } from 'shared/tools/appdev/types';

/** What this module needs from the RocketRide client. */
export interface IDeveloperClient {
	getAccountInfo(): unknown;
	developerStatus(options?: { timeout?: number }): Promise<{ developerId: string | null } | undefined>;
}

/** What this module needs from the connection manager. */
export interface IDeveloperConnection {
	getClient(): IDeveloperClient | undefined;
	isConnected(): boolean;
}

/** The resolved developer id and where it came from. */
export interface IResolvedDeveloperId {
	/** The organization's id, or '' when it has none or it is not known. */
	developerId: string;
	source: 'organization' | 'default';
	/** The live lookup answered that the org has no id yet (the wizard points at the developer-id gate). */
	developerIdMissing: boolean;
	/** The live developer_status lookup failed: the id is unknown, not absent. */
	lookupFailed: boolean;
}

/** Longest wait for the developer_status lookup before it counts as failed. */
export const STATUS_TIMEOUT_MS = 10_000;

/** Resolves the org's developer id for one connection. */
export class DeveloperIdentity {
	/**
	 * @param connection - The extension's connection manager.
	 * @param statusTimeoutMs - Limit for the live lookup (tests pass a small one).
	 * @param log - Receives a line when the lookup fails (the host passes its logger).
	 */
	constructor(
		private readonly connection: IDeveloperConnection,
		private readonly statusTimeoutMs: number = STATUS_TIMEOUT_MS,
		private readonly log?: (message: string) => void
	) {}

	/**
	 * Resolves the developer id the wizard shows.
	 *
	 * @returns The id ('' when there is none), its source, and whether the org is known to have none.
	 */
	public async resolve(): Promise<IResolvedDeveloperId> {
		const fallback: IResolvedDeveloperId = { developerId: '', source: 'default', developerIdMissing: false, lookupFailed: false };
		const client = this.connection.getClient();
		if (!client || !this.connection.isConnected()) return fallback;

		const accountInfo = client.getAccountInfo() as { organization?: { developerId?: string } } | null | undefined;
		const fromLogin = accountInfo?.organization?.developerId;
		if (fromLogin) return { ...fallback, developerId: fromLogin, source: 'organization' };

		try {
			// The typed developer_status request, bounded.
			const status = await client.developerStatus({ timeout: this.statusTimeoutMs });
			if (status?.developerId) return { ...fallback, developerId: status.developerId, source: 'organization' };
			return { ...fallback, developerIdMissing: true };
		} catch (err) {
			// OSS servers always carry an id at login, so this is a SaaS lookup
			// failure or timeout: keep why and show "not confirmed" up front.
			this.log?.(`developer_status lookup failed: ${err instanceof Error ? err.message : String(err)}`);
			return { ...fallback, lookupFailed: true };
		}
	}

}

/** The workspace half of the wizard identity (the host knows its folders). */
export interface IWizardWorkspace {
	workspaceOpen: boolean;
	existingFolders: string[];
}

/**
 * The identity the wizard shows: the resolved id and the host's scaffold target.
 *
 * @param resolved - From {@link DeveloperIdentity.resolve}.
 * @param workspace - The host's scaffold target.
 * @returns The wizard identity.
 */
export function toWizardIdentity(resolved: IResolvedDeveloperId, workspace: IWizardWorkspace): NewAppIdentity {
	return {
		developerId: resolved.developerId,
		source: resolved.source,
		workspaceOpen: workspace.workspaceOpen,
		existingFolders: workspace.existingFolders,
		developerIdMissing: resolved.developerIdMissing,
		lookupFailed: resolved.lookupFailed,
	};
}

/**
 * Builds the wizard identity, stamped with a revision, and pushes it to every
 * open wizard. Only the newest build is pushed: a slow, older refresh that
 * finishes after a newer one is dropped, and wizards ignore any identity
 * older than the one they show (isNewerIdentity).
 */
export class IdentityFeed {
	/** The revision of the most recently started build (pull or push). */
	private revision = 0;

	/** The revision of the most recently started push. Only pushes compete to be
	 *  broadcast: a pull answers one wizard and must not suppress a push the
	 *  other wizards are waiting for. */
	private latestPush = 0;

	/**
	 * @param build - Builds the current identity (may be slow: it waits on the lookup).
	 * @param broadcast - Fire-and-forget op to every attached realm.
	 */
	constructor(
		private readonly build: () => Promise<NewAppIdentity>,
		private readonly broadcast: (op: string, params: unknown) => void
	) {}

	/**
	 * Builds the identity under a new revision.
	 *
	 * @param push - Also push it to every open wizard (if still the newest).
	 * @returns The identity, stamped with its revision.
	 */
	public async refresh(push: boolean): Promise<NewAppIdentity> {
		const revision = ++this.revision;
		if (push) {
			this.latestPush = revision;
		}
		const identity: NewAppIdentity = { ...(await this.build()), revision };
		if (push && revision === this.latestPush) {
			this.broadcast('host.appdev.identityChanged', identity);
		}
		return identity;
	}
}
