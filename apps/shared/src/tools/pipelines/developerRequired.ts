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
 * none cannot run, deploy or publish anything; it registers first. On SaaS the
 * UI says so before anything else: Rocket Builder and every VS Code view
 * that edits or runs open on the gate page (DeveloperIdGate) until the id
 * is set ({@link developerGateOf} decides; developerGateWatch keeps the
 * decision current). The account is always read with
 * {@link currentAccountOf}, the one accessor that sees the server's pushes
 * in every realm.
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

/** Developer id (publisher slug) shape: lowercase letters and underscores, starting with a letter (the server re-validates and has the final word). */
const DEVELOPER_ID_RE = /^[a-z][a-z_]*$/;

// =============================================================================
// TYPES
// =============================================================================

/**
 * What the developer-id gate shows:
 * - `'pass'`: the product (offline, OSS, an organization with an id, or an
 *   account with no organization);
 * - `'loading'`: a neutral loading state, while the connected account is not
 *   known yet or its developer id is being asked of the server;
 * - `'blocked'`: the gate page, for a SaaS organization with no developer id.
 */
export type DeveloperGateState = 'pass' | 'loading' | 'blocked';

/** What the developer-id gate decides for the signed-in account ({@link developerGateOf}). */
export interface IDeveloperGate {
	/** What to show: the product, a loading state, or the gate page. */
	state: DeveloperGateState;
	/** Whether the viewer may register: true for an org admin, false for a member, undefined when the host cannot tell. */
	canRegister: boolean | undefined;
	/** The signed-in organization's id, when the account names one. */
	organizationId?: string;
	/** The signed-in organization's display name, when the account names one. */
	organizationName?: string;
	/**
	 * The organization whose developer id must be asked of the server
	 * (developer_status) before the gate can decide: its account omits the
	 * key. Set only while `state` is `'loading'` for that reason.
	 */
	awaitingStatusOf?: string;
}

/** What {@link developerGateOf} decides from. */
export interface IDeveloperGateInput {
	/** Whether the realm's connection is up (ConnectionManager.isConnected()). */
	connected: boolean;
	/**
	 * Whether the realm knows the connection's state yet (ConnectionManager.isStatusKnown()): false in a VS
	 * Code webview until a status delivery carries a settled root state, when `connected` is false for a root
	 * that may be about to connect. Absent counts as not known (the gate waits).
	 */
	statusKnown?: boolean;
	/** The account as {@link currentAccountOf} reads it; undefined until one is delivered. */
	account: IPlayAccount | null | undefined;
	/**
	 * What developer_status answered for the account's organization, when its
	 * account omits the key: the id, or '' for none (and for a lookup that
	 * failed: the server decides when Register is pressed). Undefined while
	 * it has not answered.
	 */
	statusAnswer?: string;
}

/** The two accessors {@link currentAccountOf} reads (ConnectionManager satisfies it, and so does the App Builder's bus). */
export interface IAccountSource<A> {
	/** The realm's client (the socket's own at the root, the brokered proxy in a mirrored realm), or null. */
	getClient(): unknown;
	/** The manager's own account snapshot. */
	getAccountInfo(): A | undefined;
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
 * Registering does not change the account snapshot Play and the gate read:
 * that waits for the server's account push. Until it arrives the snapshot
 * still says the organization has none, so Play would refuse to start and
 * the gate would stay shut for an id just claimed. What the server answered
 * is kept here, and read only while the snapshot still says none
 * (developerStateOf, developerGateOf). The first snapshot that names an id
 * is the server's word: the memory for that organization is dropped then,
 * and the snapshot is read from then on.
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
 * What the developer-id gate shows for this connection and account, most
 * specific case last:
 *
 * 0. The connection's state not known yet (a VS Code webview before a status
 *    delivery carries a settled root state, or a caller that does not say):
 *    loading. Read as offline it would pass, and the product would show for
 *    a moment before a connected account with no developer id shut it.
 * 1. Not connected: the product. Nothing can run offline, and editing must
 *    keep working (the VS Code sidebar keeps its sign-in footer).
 * 2. Connected, no account delivered yet: loading. Nothing of the product
 *    shows before the account is known.
 * 3. Not SaaS (the capabilities lack 'saas'): the product. An OSS server
 *    has no developer ids to set (its login carries 'rocketride').
 * 4. No organization (an account not provisioned into one yet): the
 *    product. There is no organization to register an id for and no admin
 *    to name; the server refuses its runs with its own sentence.
 * 5. The snapshot names an id, or one was registered in this page
 *    ({@link noteRegistered}): the product.
 * 6. The snapshot says none ('' or null): the gate.
 * 7. The snapshot omits the key: developer_status decides
 *    (`statusAnswer`): loading until it answers, then an id is the
 *    product and none (or a failed lookup: the server decides when Register
 *    is pressed) is the gate.
 *
 * @param input - See {@link IDeveloperGateInput}.
 * @returns What to show, whether the viewer may register, and the organization it is for.
 */
export function developerGateOf(input: IDeveloperGateInput): IDeveloperGate {
	const { connected, statusKnown = false, account, statusAnswer } = input;
	const organization = account?.organization;
	const who = {
		...(organization?.id ? { organizationId: organization.id } : {}),
		...(organization?.name ? { organizationName: organization.name } : {}),
	};

	// Step 0: the connection not heard from yet is not offline
	if (!statusKnown) return { state: 'loading', canRegister: undefined };

	// Step 1: offline is the product
	if (!connected) return { state: 'pass', canRegister: undefined };

	// Step 2: connected, and the account not known yet
	if (!account) return { state: 'loading', canRegister: undefined };

	// Step 3: OSS, and step 4: no organization, are the product
	if (!(account.capabilities ?? []).includes('saas')) return { state: 'pass', canRegister: undefined, ...who };
	if (!organization) return { state: 'pass', canRegister: undefined };

	// Step 5 and 6: what the snapshot (or a registration made here) says
	const { developerId, canRegister } = developerStateOf(account);
	if (developerId) return { state: 'pass', canRegister, ...who };
	if (lacksDeveloperId(developerId)) return { state: 'blocked', canRegister, ...who };

	// Step 7: the key absent: an id registered here, else developer_status
	if (organization.id && registeredIds.get(organization.id)) return { state: 'pass', canRegister, ...who };
	if (statusAnswer === undefined) return { state: 'loading', canRegister, ...who, awaitingStatusOf: organization.id ?? '' };
	return { state: statusAnswer ? 'pass' : 'blocked', canRegister, ...who };
}

/**
 * The account as the realm holds it NOW.
 *
 * The realm's client is read first: at the root (rocket-ui) the server's
 * account push (apaext_account) replaces the client's account, while the
 * ConnectionManager's own snapshot is the one taken at connect and is never
 * replaced by a push; in a mirrored realm (a VS Code webview) the brokered
 * client is re-seeded from the mirrored account on every delivery, so both
 * agree. The manager's snapshot answers only while there is no client.
 *
 * @param source - The realm's ConnectionManager (or the App Builder's bus).
 * @returns The account, or undefined when none is known.
 */
export function currentAccountOf<A>(source: IAccountSource<A>): A | undefined {
	const client = source.getClient() as { getAccountInfo?: () => A | undefined } | null | undefined;
	return client?.getAccountInfo?.() ?? source.getAccountInfo();
}

/**
 * Client-side developer id shape check (the server has the final word).
 *
 * @param slug - The trimmed id.
 * @returns True for lowercase letters and underscores, starting with a letter.
 */
export function isValidDeveloperId(slug: string): boolean {
	return DEVELOPER_ID_RE.test(slug);
}

// =============================================================================
// PUBLIC NAME
// =============================================================================
//
// The workspace publishes under its name (the public name) beside its
// developer id, so the name is asked for on the same step and must be a real
// one: not the default a new workspace is given at sign-up.

/** The longest a public name may be. */
export const PUBLIC_NAME_MAX = 48;

/** The names sign-up gives a new workspace: "<First>'s Workspace", else "My Workspace". */
const DEFAULT_WORKSPACE_NAME_RE = /(^my workspace$)|(['\u2019]s workspace$)/i;

/**
 * Whether a workspace's name is the one sign-up gave it (a personal
 * workspace no one has named yet).
 *
 * @param name - The workspace's name.
 * @returns True for "My Workspace" and "<First>'s Workspace".
 */
export function isDefaultWorkspaceName(name: string | null | undefined): boolean {
	return DEFAULT_WORKSPACE_NAME_RE.test((name ?? '').trim());
}

/** Characters that pass for the letters of "rocketride": digits and signs, then Cyrillic, then Greek (lower case). */
const LOOKALIKES: Record<string, string> = {
	'0': 'o', '1': 'i', '3': 'e', l: 'i', '|': 'i', '\u0131': 'i',
	'\u0433': 'r', '\u043e': 'o', '\u0441': 'c', '\u043a': 'k', '\u0435': 'e', '\u0442': 't', '\u0456': 'i', '\u04cf': 'i', '\u0501': 'd',
	'\u03bf': 'o', '\u03c2': 'c', '\u03ba': 'k', '\u03b5': 'e', '\u03c4': 't', '\u03b9': 'i', '\u03b4': 'd',
};

/** Whether a name reads as RocketRide's own, however it is spaced, punctuated or spelled with lookalikes ("sprocket" is a word of its own). */
function looksLikeRocketRide(name: string): boolean {
	const letters = Array.from(name.normalize('NFKD').toLowerCase(), (c) => LOOKALIKES[c] ?? c).join('').replace(/[^a-z]/g, '');
	return letters.replace(/sprocket/g, ' ').includes('rocketride');
}

/**
 * What is wrong with a public name, if anything.
 *
 * @param name - The name as typed.
 * @returns '' when the name is fine, else the line to show.
 */
export function publicNameProblem(name: string): string {
	const trimmed = name.trim();
	if (!trimmed) return 'Enter a public name.';
	if (trimmed.length > PUBLIC_NAME_MAX) return `Use ${PUBLIC_NAME_MAX} characters or fewer.`;
	if (DEFAULT_WORKSPACE_NAME_RE.test(trimmed)) return 'Use your own name or your studio\u2019s.';
	if (looksLikeRocketRide(trimmed)) return 'Only RocketRide publishes under that name.';
	return '';
}

/**
 * The public name field's first value: the workspace's name, unless it is a
 * default one; then the person's own name; else ''.
 *
 * @param workspaceName - The workspace's current name.
 * @param personName - The signed-in person's name.
 * @returns The value to start with.
 */
export function publicNameDefault(workspaceName: string | undefined, personName: string | undefined): string {
	const workspace = (workspaceName ?? '').trim();
	if (workspace && !DEFAULT_WORKSPACE_NAME_RE.test(workspace)) return workspace;
	return (personName ?? '').trim();
}
