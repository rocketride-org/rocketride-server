// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SHARE BOX: what the share confirm box says
// =============================================================================
//
// Before an app goes to a team or the whole workspace, one box says who gets
// it, which version, who pays and what it needs. A share points the list at
// one version: it stays there until someone shares a newer one. What the box
// says depends on whose app it is:
//   own         the workspace's own app
//   sub         a subscription from another maker
//   wall        free to open, with paid extras
//   link        another maker's free app: the team gets a link to it
//   rocketride  one of RocketRide's own apps
// Pure: no React, no fetch.

// =============================================================================
// TYPES
// =============================================================================

/** Whose app it is, as the box words it. */
export type ShareKind = 'own' | 'sub' | 'wall' | 'link' | 'rocketride';

/** The facts of the app the box reads. */
export interface ShareBoxApp {
	/** Its name. */
	name: string;
	/** The publisher's developer id (`acme` for `acme.chat`). */
	publisher?: string;
	/** Its monetization model: 'free', 'paywall' or 'subscription'. */
	mode?: string;
}

/** The list it goes to. */
export interface ShareBoxTarget {
	/** The team's name, or the workspace's. */
	name: string;
	/** The whole workspace. */
	everyone: boolean;
}

/** What the box is asked about. */
export interface ShareBoxInput {
	app: ShareBoxApp;
	target: ShareBoxTarget;
	/** The workspace's name. */
	workspace: string;
	/** The workspace's developer id, if it has one. */
	developerId?: string | null;
	/** The version to share. */
	version: number;
	/** The version the person runs now, if any. */
	using?: number;
	/** On an update: the version the list has now. */
	was?: number;
	/** A newer version than the one shared, if there is one. */
	newer?: number | null;
	/** The workspace's plan for a paid app: its name (when known) and status. Null: none. */
	plan?: { name?: string; status: string } | null;
	/** What it needs connected, in a sentence ('' or absent: nothing). */
	needs?: string;
	/** The app is on the person's own Desktop. */
	onDesktop?: boolean;
}

/** One line of the box: its icon, its small label and its sentence. */
export interface ShareBoxRow {
	icon: 'users' | 'refresh' | 'tag' | 'card' | 'plug';
	label: string;
	text: string;
}

/** Everything the box says. */
export interface ShareBoxLines {
	kind: ShareKind;
	/** The heading, with its question mark. */
	title: string;
	/** The line under the heading ('' on an update). */
	sub: string;
	rows: ShareBoxRow[];
	/** A newer version to offer instead, or null. */
	newer: number | null;
	/** The button's word. */
	action: 'Share' | 'Update';
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * Whose app it is.
 *
 * @param app - The app.
 * @param developerId - The workspace's developer id, if any.
 * @returns The kind.
 */
export function shareKind(app: ShareBoxApp, developerId?: string | null): ShareKind {
	if (app.publisher === 'rocketride') return 'rocketride';
	if (developerId && app.publisher === developerId) return 'own';
	if (app.mode === 'paywall') return 'wall';
	if (app.mode === 'subscription') return 'sub';
	return 'link';
}

/**
 * A name with its possessive: "Acme's", "Ops'".
 *
 * @param name - The name.
 * @returns The possessive.
 */
function poss(name: string): string {
	return name + (/s$/i.test(name) ? '’' : '’s');
}

/**
 * The newest version a list can be pointed at: built, and not failed or
 * turned down; for another maker's app, one the store serves.
 *
 * @param rail - The app's versions, as `listDeployments` reads them.
 * @param own - Whether it is the workspace's own app.
 * @returns The version, or null when there is none.
 */
export function newestVersion(rail: ReadonlyArray<{ registryVersion: number; state?: string; buildStatus?: string; rungs?: readonly string[] }>, own: boolean): number | null {
	let best: number | null = null;
	for (const row of rail) {
		if (row.buildStatus !== 'ok' || row.state === 'failed' || row.state === 'rejected') continue;
		if (!own && !(row.rungs ?? []).includes('public')) continue;
		if (best === null || row.registryVersion > best) best = row.registryVersion;
	}
	return best;
}

/**
 * What the share box says, in plain sentences (no counts).
 *
 * @param input - See {@link ShareBoxInput}.
 * @returns The heading, the line under it, the rows and the button's word.
 */
export function shareLines(input: ShareBoxInput): ShareBoxLines {
	const { app, target, workspace, version: v, was, plan } = input;
	const kind = shareKind(app, input.developerId);
	const up = typeof was === 'number';
	const to = target.everyone ? `everyone in ${workspace}` : target.name;
	const all = target.everyone ? `Everyone in ${workspace}` : target.name;
	const maker = app.publisher || 'its maker';
	const paid = kind === 'sub' || kind === 'wall';

	const title = up ? `Update ${app.name} for ${to}?` : `Share ${app.name} with ${to}?`;
	const mine = input.onDesktop ? ' Yours stays where it is.' : '';
	const sub = up
		? ''
		: kind === 'link'
			? `They get a link on their Desktop.${mine}`
			: `${target.everyone ? `It goes on the Desktop of everyone in ${workspace}.` : 'It goes on the Desktop of everyone on the team.'}${mine}`;

	const gets = up
		? `${all} has version ${was}. They will get version ${v}.`
		: kind === 'link'
			? `${all} gets a link to ${poss(maker)} app on their Desktop. It stays ${poss(maker)}.`
			: `${all} gets it on their Desktop.`;

	const updaters = target.everyone ? 'Only workspace admins can update it.' : `People who can share with ${to} or add from the Catalog can update it.`;
	const version = up
		? ''
		: kind === 'own'
			? `Version ${v}${v === input.using ? ', the one you use' : ''}. It stays on version ${v} until you share a newer one.`
			: kind === 'link' || paid
				? `Version ${v} from ${maker}. It stays on the version shared. ${updaters}`
				: `Version ${v}. It stays on version ${v} until you share a newer one.`;

	const planWords = plan ? `${plan.name ? `: ${plan.name}, ` : ', '}${plan.status === 'trialing' ? 'on a free trial' : 'paid'}.` : '';
	const pays =
		kind === 'sub'
			? plan
				? `The workspace pays for it${planWords}`
				: `${all} can’t open it until ${workspace} subscribes. Subscribe on its Catalog page.`
			: kind === 'wall'
				? plan
					? `The workspace pays for the extras${planWords}`
					: `The free part opens now. The paid extras stay locked until ${workspace} subscribes.`
				: kind === 'rocketride'
					? 'Part of RocketRide. Runs are paid by the workspace.'
					: 'Runs are paid by the workspace.';

	const rows: ShareBoxRow[] = [{ icon: up ? 'refresh' : 'users', label: up ? 'Version' : 'Who gets it', text: gets }];
	if (version) rows.push({ icon: 'tag', label: 'Version', text: version });
	if (!up) {
		rows.push({ icon: 'card', label: 'Who pays', text: pays });
		if (input.needs) rows.push({ icon: 'plug', label: 'Connections', text: input.needs });
	}
	const newer = !up && typeof input.newer === 'number' && input.newer > v ? input.newer : null;
	return { kind, title, sub, rows, newer, action: up ? 'Update' : 'Share' };
}
