// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * What an organization with no developer id may do: nothing, until an org
 * admin registers one.
 *
 * Every run is named `<developerId>.<pipeline>.<source>`, and the id is the
 * organization's: an org admin claims it once. An organization that has
 * none cannot run, deploy or publish anything; it registers first (Rod's
 * ruling, item 54, and the developer-id gate of 2026-12-05). On SaaS the
 * UI says so before anything else: Rocket Builder and every VS Code view
 * that edits or runs open on the gate page (DeveloperIdGate) until the id
 * is set ({@link developerGateOf} decides).
 *
 * Behind the gate, a run that is still asked for without an id fails with
 * one plain sentence ({@link DEVELOPER_REQUIRED_MESSAGE}):
 * - the host already knows the account has no id: Play asks nothing of the
 *   server and starts nothing;
 * - the host could not tell (or the account changed under it) and the
 *   server refuses the run: the refusal is recognised by its CODE and what
 *   it says the account REQUIRES (`requires: 'developerId'`), never by its
 *   words. The field alone is not enough: a malformed developer segment in
 *   an address is refused with the same code and field, by an organization
 *   that has an id.
 * The agent's client tool tells the model the same thing in a sentence
 * (DEVELOPER_REQUIRED_GUIDANCE). The words live here once.
 *
 * Pure: tested under node:test without a server.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's code for a call refused because one argument is not acceptable. */
export const TASK_INVALID_ARGUMENT = 'TASK_INVALID_ARGUMENT';

/** What that refusal says the account requires when the organization has no developer id to run under. */
export const DEVELOPER_ID_REQUIRED = 'developerId';

/** What a Play in an organization with no developer id fails with: what is missing, and where it is set. */
export const DEVELOPER_REQUIRED_MESSAGE = 'Your organization has no developer id, so nothing can run yet. An org admin registers it on the page RocketRide opens with.';

/** What the agent's client tool adds to that refusal, for the model. */
export const DEVELOPER_REQUIRED_GUIDANCE =
	"The user's organization has no developer id, so no pipeline can run until an org admin registers one on the page RocketRide opens with. Tell the user that, and stop; do not call use again until they say it is done.";

// =============================================================================
// TYPES
// =============================================================================

/** What the developer-id gate decides for the signed-in account ({@link developerGateOf}). */
export interface IDeveloperGate {
	/** True when the UI must show only the gate page: a SaaS organization known to have no developer id. */
	blocked: boolean;
	/** Whether the viewer may register: true for an org admin, false for a member, undefined when the host cannot tell. */
	canRegister: boolean | undefined;
	/** The signed-in organization's id, when the account names one. */
	organizationId?: string;
	/** The signed-in organization's display name, when the account names one. */
	organizationName?: string;
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * Whether the host KNOWS the account has no developer id.
 *
 * `''` is "the organization has none"; `undefined` and `null` are "the host
 * cannot tell" (no account yet, a host that does not report it), and an
 * unknown id must never read as none: the server decides then.
 *
 * @param developerId - The organization's developer id as the host knows it.
 * @returns True only for a known empty id.
 */
export function lacksDeveloperId(developerId: string | null | undefined): boolean {
	return developerId === '';
}

/** The part of a connection's account a Play and the gate read (the SDK's account info satisfies it). */
export interface IPlayAccount {
	/** What the server offers ('saas' on the hosted platform); absent when the host does not report it. */
	capabilities?: readonly string[];
	/** The signed-in organization; absent when the account names none. */
	organization?: { id?: string; name?: string; developerId?: string | null; permissions?: readonly string[] } | null;
}

/**
 * The developer ids registered in this page, by organization.
 *
 * Registering does not change the account snapshot a Play reads: that
 * waits for the server's account push. Until it arrives the snapshot still
 * says the organization has none, and Play would offer the registration
 * again for an id just claimed. What the server answered is kept here, and
 * read only while the snapshot still says none (developerStateOf). The
 * first snapshot that names an id is the server's word: the memory for that
 * organization is dropped then, and the snapshot is read from then on.
 */
const registeredIds = new Map<string, string>();

/**
 * Remember an id the server has just registered for an organization.
 *
 * @param organizationId - The organization the registration was made for, read BEFORE the call (an organization switch during it must not file the id under the new one).
 * @param developerId - The id as the server registered it; an empty one is not remembered.
 */
export function noteRegistered(organizationId: string | null | undefined, developerId: string): void {
	if (organizationId && developerId) registeredIds.set(organizationId, developerId);
}

/**
 * What a Play needs to know of the signed-in account.
 *
 * Only an id the organization REPORTS as empty ('' or null) is none: a
 * server that does not send the key at all says nothing, and nothing must
 * never block a Play. Its admin is the one who may register. With no
 * organization (not signed in yet, a host that does not report it) both
 * are unknown.
 *
 * @param account - The connection's account info, or nothing.
 * @returns The developer id as {@link lacksDeveloperId} reads it, and whether the viewer may register.
 */
export function developerStateOf(account: IPlayAccount | null | undefined): { developerId: string | undefined; canRegister: boolean | undefined } {
	const organization = account?.organization;
	if (!organization) return { developerId: undefined, canRegister: undefined };
	const canRegister = (organization.permissions ?? []).includes('org.admin');
	// The key absent: the server did not say, and the server decides
	if (!('developerId' in organization)) return { developerId: undefined, canRegister };
	// The snapshot names an id: the server's word, and what was remembered is done with
	if (organization.developerId) {
		if (organization.id) registeredIds.delete(organization.id);
		return { developerId: organization.developerId, canRegister };
	}
	// None in the snapshot, but registered here since: the push has not caught up yet
	const registered = organization.id ? registeredIds.get(organization.id) : undefined;
	return { developerId: registered || '', canRegister };
}

/**
 * Whether an error is a run the server refused because the organization has
 * no developer id. The code and what the refusal says the account requires
 * decide, never the message: the message is written for people and names
 * the CLI and the SDK.
 *
 * @param err - What the failed call threw.
 * @returns True for a `TASK_INVALID_ARGUMENT` refusal that requires `developerId`.
 */
export function isDeveloperRequiredRefusal(err: unknown): boolean {
	// Step 1: only an object can carry the server's code
	if (typeof err !== 'object' || err === null) return false;

	// Step 2: the marker on the exception, else on the server's packet the SDK keeps
	const carrier = err as { code?: unknown; requires?: unknown; dapResult?: { requires?: unknown } };
	if (carrier.code !== TASK_INVALID_ARGUMENT) return false;
	return carrier.requires === DEVELOPER_ID_REQUIRED || carrier.dapResult?.requires === DEVELOPER_ID_REQUIRED;
}

/**
 * Whether the UI must stop at the developer-id gate for this account.
 *
 * Blocked only on SaaS (the account's capabilities name 'saas') AND when
 * the organization is KNOWN to have no id ({@link developerStateOf} says
 * ''): an id the host cannot tell never blocks (the server decides then),
 * and an OSS server has no developer ids to set. An id registered in this
 * page ({@link noteRegistered}) opens the gate before the account push
 * names it.
 *
 * @param account - The connection's account info, or nothing.
 * @returns Whether the gate is shut, whether the viewer may register, and the organization it is for.
 */
export function developerGateOf(account: IPlayAccount | null | undefined): IDeveloperGate {
	const { developerId, canRegister } = developerStateOf(account);
	const saas = (account?.capabilities ?? []).includes('saas');
	const organization = account?.organization;
	return {
		blocked: saas && lacksDeveloperId(developerId),
		canRegister,
		...(organization?.id ? { organizationId: organization.id } : {}),
		...(organization?.name ? { organizationName: organization.name } : {}),
	};
}
