// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TEAMS AND PEOPLE PANES: Settings > Workspace > Teams and People
// =============================================================================
//
// Teams: the workspace's card with each team (its name, "(default)", who is
// on it) opening the team's own page, "+ New team" for workspace admins, and
// "How teams work" under it. A team's page: its people (Add people,
// Permissions, Remove, which asks first) and, when the server takes app
// requests, its apps (Add app from your Desktop, Remove) and the whole
// workspace's page, "Everyone", for its admins.
//
// People: everyone in the workspace with their teams as chips, then who is
// invited, with Invite people, Resend and Cancel invite for admins, and
// the workspace role and Remove from workspace in a row's "..." menu.
//
// Drawn with the Settings classes, so each host's theme shows through. The
// changes go through the account provider's calls; a team's apps change
// through the app's publish targets, as Share does on the Desktop.
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import { ChevronRight, Plus, UserPlus } from 'lucide-react';
import { Ask, QuietCount, RowMenu } from '../../../components/settings/SettingsParts';
import { setSettingsDeep } from '../../../components/settings/settingsDeep';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import { showToast } from '../../../components/toast/Toast';
import { ConnectionManager } from '../../../connection/connection';
import { shareTargets } from '../../desktop/teamShare';
import { requestsOn } from '../../requests/requestRule';
import { TileIcon } from '../../desktop/TileIcon';
import type { ConnectResult, MemberRecord, TeamDetail, TeamRecord } from '../types';
import { initials, PERMS } from './shared';

// =============================================================================
// RULES (pure)
// =============================================================================

/** The id of the whole workspace's own page. */
const EVERYONE = '@org';

/** The permissions a person gets on a team they are added to or invited into. */
const TEAM_PERMS = ['task.control', 'task.monitor'];

/**
 * Names as a sentence: "Ana", "Ana and Bo", "Ana, Bo and Cy".
 *
 * @param names - The names.
 * @returns The sentence.
 */
function nameList(names: readonly string[]): string {
	if (names.length < 2) return names.join('');
	return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * Who is on a team, short: first names, four at most, then "and N more".
 *
 * @param names - Full names.
 * @returns The line, or "No one yet".
 */
function shortNames(names: readonly string[]): string {
	const first = names.map((n) => n.trim().split(/\s+/)[0] ?? n);
	if (!first.length) return 'No one yet';
	return first.length <= 4 ? nameList(first) : `${first.slice(0, 3).join(', ')} and ${first.length - 3} more`;
}

/**
 * The people in the workspace who are on a team (joined, not invited).
 *
 * @param members - The workspace's people.
 * @param teamId - The team.
 * @returns Them, by name.
 */
function peopleOn(members: readonly MemberRecord[], teamId: string): MemberRecord[] {
	return members.filter((m) => m.status !== 'pending' && (m.teams ?? []).some((t) => t.id === teamId)).sort((a, b) => a.displayName.localeCompare(b.displayName));
}

/**
 * Whether a team is someone's only team: they join the default team when
 * they leave it (or it is deleted).
 *
 * @param member - The person.
 * @param teamId - The team.
 * @returns True when it is their one team.
 */
export function onlyOn(member: MemberRecord, teamId: string): boolean {
	const teams = member.teams ?? [];
	return teams.length === 1 && teams[0]?.id === teamId;
}

/**
 * Why a team cannot be deleted, or '' when it can.
 *
 * @param teamId - The team.
 * @param teams - Every team.
 * @param defaultId - The default team's id.
 * @returns The reason.
 */
function whyKeepTeam(teamId: string, teams: readonly TeamRecord[], defaultId: string | null | undefined): string {
	if (teams.length < 2) return 'A workspace needs at least one team.';
	if (teamId === defaultId) return 'This is the default team. New people join it.';
	return '';
}

// =============================================================================
// SHARED BITS
// =============================================================================

/** A team's name with "(default)" after it. */
const TeamName: React.FC<{ name: string; isDefault: boolean }> = ({ name, isDefault }) => (
	<>
		{name}
		{isDefault && <span className="rr-set-default">(default)</span>}
	</>
);

/** One person: initials, name with "(you)" and a role pill, the email under it, then what is on the right. */
const PersonRow: React.FC<{ name: string; email?: string; you?: boolean; role?: string; invited?: boolean; children?: React.ReactNode }> = ({ name, email, you, role, invited, children }) => (
	<div className="rr-set-person">
		<span className={`rr-set-av${invited ? ' is-invited' : ''}`} aria-hidden="true">
			{initials(name, email ?? '')}
		</span>
		<div className="rr-set-pmain">
			<div className="rr-set-pname">
				<span>{name || email}</span>
				{you && <span className="rr-set-you">(you)</span>}
				{role && <span className="rr-set-role">{role}</span>}
			</div>
			{email && <span className="rr-set-mail">{email}</span>}
		</div>
		{children}
	</div>
);

/**
 * Runs a change and says how it went.
 *
 * @param action - The change.
 * @param done - The toast after it.
 * @returns True when it went.
 */
async function attempt(action: () => Promise<unknown>, done: string): Promise<boolean> {
	try {
		await action();
		if (done) showToast(done);
		return true;
	} catch (err) {
		showToast(err instanceof Error && err.message ? err.message : 'That could not be changed. Try again.');
		return false;
	}
}

// =============================================================================
// TEAMS
// =============================================================================

/** Props for {@link TeamsPane}. */
export interface ITeamsPaneProps {
	teams: TeamRecord[];
	members: MemberRecord[];
	teamDetail: TeamDetail | null;
	authUser: ConnectResult | null;
	isOrgAdmin: boolean;
	onLoadTeamDetail: (teamId: string) => void;
	onCreateTeam: (name: string) => Promise<void>;
	onDeleteTeam: (teamId: string) => Promise<void>;
	onAddTeamMember: (params: { teamId: string; userId: string; permissions: string[] }) => Promise<void>;
	onRemoveTeamMember: (params: { teamId: string; userId: string }) => Promise<void>;
	onEditTeamMemberPerms: (params: { teamId: string; userId: string; permissions: string[] }) => Promise<void>;
	/** Opens another Settings section (How teams work links to Workspaces). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

/**
 * Settings > Workspace > Teams: the list, or one team's page.
 *
 * @param props - See {@link ITeamsPaneProps}.
 * @returns The pane.
 */
export const TeamsPane: React.FC<ITeamsPaneProps> = (props) => {
	injectSettingsStyles();
	const { teams, members, authUser, isOrgAdmin, onCreateTeam, onLoadTeamDetail, onNavigateSection } = props;
	const [open, setOpen] = useState<string | null>(null);
	const [naming, setNaming] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const org = authUser?.organization ?? null;
	const defaultId = org?.defaultDevTeamId ?? null;
	const joined = members.filter((m) => m.status !== 'pending');
	// Team and Everyone app lists read the tiles' team:/org marks, which exist only when the layout pushes (requestsOn reads desktopLayout.push)
	const pushes = requestsOn(authUser);
	const showEveryone = isOrgAdmin && pushes && joined.length > 1;

	// A team's page is one level down: the head band's arrow comes back to the list
	useEffect(() => {
		if (!open) {
			setSettingsDeep(null);
			return undefined;
		}
		if (open !== EVERYONE) onLoadTeamDetail(open);
		setSettingsDeep({ label: 'Back to Teams', back: () => setOpen(null) });
		return () => setSettingsDeep(null);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- load once per page
	}, [open]);

	// A team deleted elsewhere: back to the list
	const team = open && open !== EVERYONE ? teams.find((t) => t.id === open) : undefined;
	useEffect(() => {
		if (open && open !== EVERYONE && teams.length && !team) setOpen(null);
	}, [open, team, teams.length]);

	if (open === EVERYONE && showEveryone) return <EveryonePage authUser={authUser} members={members} />;
	if (team) return <TeamPage {...props} team={team} defaultId={defaultId} onGone={() => setOpen(null)} />;

	/** Makes a team from the name field. */
	const create = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		const name = (naming ?? '').trim();
		if (!name) {
			setError('Give the team a name.');
			return;
		}
		if (teams.some((t) => t.name.toLowerCase() === name.toLowerCase())) {
			setError(`There is already a team called ${name}.`);
			return;
		}
		setBusy(true);
		if (await attempt(() => onCreateTeam(name), `${name} is ready. Add people to it from its page.`)) setNaming(null);
		setBusy(false);
	};

	const defaultName = teams.find((t) => t.id === defaultId)?.name ?? 'the default team';
	return (
		<div className="rr-set-stack">
			<div className="rr-set-card">
				<div className="rr-set-card-head">
					<h4>{org?.name ?? 'Teams'}</h4>
					{isOrgAdmin && (
						<button type="button" className="rr-set-btn is-ink" aria-expanded={naming !== null} disabled={naming !== null} onClick={() => setNaming('')}>
							<Plus size={14} aria-hidden="true" />
							New team
						</button>
					)}
				</div>
				{naming !== null && (
					<form className="rr-set-inline" onSubmit={(e) => void create(e)} noValidate>
						<input
							className={`rr-set-input${error ? ' is-error' : ''}`}
							value={naming}
							onChange={(e) => {
								setNaming(e.target.value);
								setError(null);
							}}
							placeholder="Team name"
							aria-label="New team name"
							maxLength={32}
							autoFocus
						/>
						<button type="submit" className="rr-set-btn is-ink" disabled={busy}>
							Create
						</button>
						<button
							type="button"
							className="rr-set-btn is-quiet"
							onClick={() => {
								setNaming(null);
								setError(null);
							}}
						>
							Cancel
						</button>
					</form>
				)}
				{error && naming !== null && (
					<p className="rr-set-error" role="alert" style={{ margin: '0 0 14px' }}>
						{error}
					</p>
				)}
				<div>
					{showEveryone && (
						<button type="button" className="rr-set-teamlink" onClick={() => setOpen(EVERYONE)}>
							<span className="rr-set-row-main">
								<b>Everyone</b>
								<span>The whole workspace</span>
							</span>
							<span className="rr-set-go" aria-hidden="true">
								<ChevronRight size={16} />
							</span>
						</button>
					)}
					{teams.map((t) => (
						<button key={t.id} type="button" className="rr-set-teamlink" onClick={() => setOpen(t.id)}>
							<span className="rr-set-row-main">
								<b>
									<TeamName name={t.name} isDefault={t.id === defaultId} />
								</b>
								<span>{shortNames(peopleOn(members, t.id).map((m) => m.displayName || m.email))}</span>
							</span>
							<span className="rr-set-go" aria-hidden="true">
								<ChevronRight size={16} />
							</span>
						</button>
					))}
					{!teams.length && <p className="rr-set-empty">This workspace has no teams.</p>}
				</div>
			</div>
			<TeamsHowList admin={isOrgAdmin} pushes={pushes} defaultName={defaultName} onWorkspaces={onNavigateSection ? () => onNavigateSection('workspace:workspaces') : undefined} />
		</div>
	);
};

/**
 * "How teams work": quiet lines under the list. Admins read the rules they
 * keep; members read what a team means for them.
 *
 * @param props - Whether the reader is an admin, whether the layout pushes team apps, the default team's name, and the way to Workspaces.
 * @returns The lines.
 */
const TeamsHowList: React.FC<{ admin: boolean; pushes: boolean; defaultName: string; onWorkspaces?: (() => void) | undefined }> = ({ admin, pushes, defaultName, onWorkspaces }) => (
	<section className="rr-set-how" aria-label="How teams work">
		<h5>How teams work</h5>
		<ul>
			{admin ? (
				<>
					<li>Each team has a list of apps. Everyone on the team gets them on their Desktop.</li>
					<li>People with permission change a team’s list.{pushes && ' Workspace admins change Everyone, the list for the whole workspace.'}</li>
					<li>Everyone is on a team. New people join {defaultName}, the default team, unless you pick another.</li>
					<li>Take someone off their last team and they join {defaultName}.</li>
					<li>Workspace admins change any team. Team admins add and remove people on their own.</li>
				</>
			) : (
				<>
					<li>Each team has a list of apps, and they are on your Desktop.{pushes && ' Remove one and it stays off until the team adds it again.'}</li>
					<li>Workspace admins and team admins add and remove people.</li>
					<li>
						You can’t leave a team yourself. You can leave the workspace from{' '}
						{onWorkspaces ? (
							<button type="button" className="rr-set-link" onClick={onWorkspaces}>
								Workspaces
							</button>
						) : (
							'Workspaces'
						)}
						.
					</li>
				</>
			)}
		</ul>
	</section>
);

/** Props for {@link TeamPage}. */
interface ITeamPageProps extends ITeamsPaneProps {
	team: TeamRecord;
	defaultId: string | null;
	onGone: () => void;
}

/**
 * One team's page: its people, then its apps.
 *
 * @param props - See {@link ITeamPageProps}.
 * @returns The page.
 */
const TeamPage: React.FC<ITeamPageProps> = ({ team, teams, members, teamDetail, authUser, isOrgAdmin, defaultId, onDeleteTeam, onAddTeamMember, onRemoveTeamMember, onEditTeamMemberPerms, onGone }) => {
	const me = authUser?.userId ?? '';
	const myTeam = authUser?.organization?.teams?.find((t) => t.id === team.id);
	const canAdd = isOrgAdmin || (myTeam?.permissions?.includes('team.admin') ?? false);
	const detail = teamDetail?.id === team.id ? teamDetail : null;
	// You first, then by name
	const on = peopleOn(members, team.id).sort((a, b) => (b.userId === me ? 1 : 0) - (a.userId === me ? 1 : 0));
	const isDefault = team.id === defaultId;
	const [adding, setAdding] = useState<string[] | null>(null);
	// One row question at a time: perms null asks Remove, a list is the Permissions form
	const [asking, setAsking] = useState<{ id: string; perms: string[] | null } | null>(null);
	const [deleting, setDeleting] = useState(false);
	const [busy, setBusy] = useState(false);
	const why = whyKeepTeam(team.id, teams, defaultId);
	const notOn = members.filter((m) => m.status !== 'pending' && !on.some((p) => p.userId === m.userId));

	/** Adds the picked people. */
	const add = async (): Promise<void> => {
		if (!adding?.length) return;
		setBusy(true);
		const names: string[] = [];
		for (const id of adding) {
			const p = members.find((m) => m.userId === id);
			if (await attempt(() => onAddTeamMember({ teamId: team.id, userId: id, permissions: TEAM_PERMS }), '')) names.push((p?.displayName || p?.email || '').split(/\s+/)[0] ?? '');
		}
		if (names.length) showToast(`${nameList(names)} ${names.length === 1 ? 'is' : 'are'} on ${team.name} now.`);
		setAdding(null);
		setBusy(false);
	};

	/** Takes someone off the team. */
	const remove = async (p: MemberRecord): Promise<void> => {
		setBusy(true);
		await attempt(() => onRemoveTeamMember({ teamId: team.id, userId: p.userId }), `${p.displayName || p.email} is off ${team.name}.`);
		setAsking(null);
		setBusy(false);
	};

	/** Saves the picked permissions. */
	const savePerms = async (p: MemberRecord, perms: string[]): Promise<void> => {
		setBusy(true);
		if (await attempt(() => onEditTeamMemberPerms({ teamId: team.id, userId: p.userId, permissions: perms }), `${p.displayName || p.email}’s permissions are saved.`)) setAsking(null);
		setBusy(false);
	};

	/** Deletes the team after its question. */
	const del = async (): Promise<void> => {
		setBusy(true);
		if (await attempt(() => onDeleteTeam(team.id), `${team.name} is deleted.`)) onGone();
		setBusy(false);
		setDeleting(false);
	};

	const defaultName = teams.find((t) => t.id === defaultId)?.name ?? 'the default team';
	// Who the server moves to the default team when this one goes (invited people too)
	const moving = isDefault || !defaultId ? [] : members.filter((m) => onlyOn(m, team.id));
	return (
		<div className="rr-set-stack">
			<div className="rr-set-card">
				<div className="rr-set-card-head">
					<h4 tabIndex={-1}>
						<TeamName name={team.name} isDefault={isDefault} /> <QuietCount n={on.length} />
					</h4>
					{(canAdd || isOrgAdmin) && (
						<span className="rr-set-btns">
							{canAdd && (
								<button type="button" className="rr-set-btn" aria-expanded={adding !== null} disabled={adding !== null} onClick={() => setAdding([])}>
									<UserPlus size={14} aria-hidden="true" />
									Add people
								</button>
							)}
							{isOrgAdmin && <RowMenu label={`More for ${team.name}`} items={[{ label: 'Delete team', onPick: () => setDeleting(true), why: why || undefined }]} />}
						</span>
					)}
				</div>
				{deleting && (
					<Ask yes="Delete team" busy={busy} onYes={() => void del()} onNo={() => setDeleting(false)}>
						Delete <b>{team.name}</b>? Its people stay in the workspace.
						{moving.length > 0 && (
							<>
								{' '}
								{nameList(moving.map((m) => m.displayName || m.email))} {moving.length === 1 ? 'is' : 'are'} on no other team, so {moving.length === 1 ? 'joins' : 'join'} <b>{defaultName}</b> and can run and watch its apps.
							</>
						)}{' '}
						Apps shared only with {team.name} leave their Desktops.
					</Ask>
				)}
				{adding !== null && (
					<div className="rr-set-form" role="group" aria-label={`Add people to ${team.name}`}>
						<p className="rr-set-note">People in the workspace. Someone new is invited from People first.</p>
						{notOn.length ? (
							<div className="rr-set-pick">
								{notOn.map((m) => (
									<label key={m.userId}>
										<input type="checkbox" checked={adding.includes(m.userId)} onChange={(e) => setAdding(e.target.checked ? [...adding, m.userId] : adding.filter((x) => x !== m.userId))} />
										<span>{m.displayName || m.email}</span>
									</label>
								))}
							</div>
						) : (
							<p className="rr-set-empty">Everyone in the workspace is on {team.name}.</p>
						)}
						<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
							<button type="button" className="rr-set-btn" onClick={() => setAdding(null)}>
								Cancel
							</button>
							<button type="button" className="rr-set-btn is-ink" disabled={busy || !adding.length} onClick={() => void add()}>
								Add to {team.name}
							</button>
						</div>
					</div>
				)}
				{on.length === 0 && <p className="rr-set-empty">No one is on this team yet.</p>}
				{on.map((p) => {
					const isMe = p.userId === me;
					const held = detail?.members.find((d) => d.userId === p.userId);
					const admin = held?.permissions.includes('team.admin') ?? false;
					// This row's open question: a list is the Permissions form, null the Remove question
					const perms = asking?.id === p.userId ? asking.perms : undefined;
					const last = onlyOn(p, team.id);
					return (
						<React.Fragment key={p.userId}>
							<PersonRow name={p.displayName} email={isOrgAdmin || isMe ? p.email : ''} you={isMe} role={isOrgAdmin && admin ? 'Team admin' : ''}>
								{canAdd && !isMe && <RowMenu label={`More for ${p.displayName || p.email}`} items={[...(held ? [{ label: 'Permissions', onPick: () => setAsking({ id: p.userId, perms: held.permissions }) }] : []), { label: `Remove from ${team.name}`, onPick: () => setAsking({ id: p.userId, perms: null }) }]} />}
							</PersonRow>
							{perms && (
								<div className="rr-set-person-ask">
									<div className="rr-set-form" role="group" aria-label={`Permissions for ${p.displayName} on ${team.name}`}>
										<div className="rr-set-pick">
											{PERMS.map((x, i) => (
												<label key={x.key}>
													<input type="checkbox" autoFocus={i === 0} checked={perms.includes(x.key)} onChange={(e) => setAsking({ id: p.userId, perms: e.target.checked ? [...perms, x.key] : perms.filter((k) => k !== x.key) })} />
													<span>{x.desc}</span>
												</label>
											))}
										</div>
										<div className="rr-set-actions">
											<button type="button" className="rr-set-btn" onClick={() => setAsking(null)}>
												Cancel
											</button>
											<button type="button" className="rr-set-btn is-ink" disabled={busy || !perms.length} onClick={() => void savePerms(p, perms)}>
												Save
											</button>
										</div>
									</div>
								</div>
							)}
							{perms === null && (
								<div className="rr-set-person-ask">
									{last && isDefault ? (
										<Ask onNo={() => setAsking(null)}>
											{p.displayName} is only on {team.name}, the default team. Everyone needs a team: add them to another team first.
										</Ask>
									) : (
										<Ask yes="Remove" busy={busy} onYes={() => void remove(p)} onNo={() => setAsking(null)}>
											Remove <b>{p.displayName}</b> from {team.name}? Apps they have only from {team.name} leave their Desktop.
											{last && defaultId ? ` It is their only team, so they join ${defaultName}, the default team.` : ''}
										</Ask>
									)}
								</div>
							)}
						</React.Fragment>
					);
				})}
			</div>
			{/* Same gate as Everyone: no push, no team marks to list */}
			{requestsOn(authUser) && on.some((p) => p.userId === me) && <AppsCard authUser={authUser} listId={team.id} listName={team.name} people={on.length} />}
			{!canAdd && <p className="rr-set-help">Workspace admins and team admins add and remove people.</p>}
		</div>
	);
};

/**
 * The whole workspace's page: its apps, which everyone gets.
 *
 * @param props - The sign-in reply and the workspace's people.
 * @returns The page.
 */
const EveryonePage: React.FC<{ authUser: ConnectResult | null; members: MemberRecord[] }> = ({ authUser, members }) => (
	<div className="rr-set-stack">
		<AppsCard authUser={authUser} listId={EVERYONE} listName="Everyone" people={members.filter((m) => m.status !== 'pending').length} />
	</div>
);

// =============================================================================
// A LIST'S APPS
// =============================================================================

/** An app as the cards draw it. */
interface IListApp {
	id: string;
	name: string;
	description?: string | undefined;
	icon?: string | undefined;
	registryVersion?: number | undefined;
}

/**
 * The apps a list puts on Desktops, as this person's own Desktop shows them:
 * apps whose tile carries the list's mark.
 *
 * @param authUser - The sign-in reply.
 * @param listId - A team's id, or {@link EVERYONE}.
 * @returns The apps.
 */
function appsOfList(authUser: ConnectResult | null, listId: string): IListApp[] {
	const mark = listId === EVERYONE ? 'org' : `team:${listId}`;
	const ids = new Set<string>();
	for (const g of authUser?.desktopLayout?.groups ?? []) for (const a of g.apps) if (a.by.includes(mark)) ids.add(a.id);
	return (authUser?.apps ?? []).filter((a) => ids.has(a.id));
}

/**
 * The apps on this person's own Desktop that they put there.
 *
 * @param authUser - The sign-in reply.
 * @returns The apps.
 */
function myDesktopApps(authUser: ConnectResult | null): IListApp[] {
	const ids = new Set<string>();
	for (const g of authUser?.desktopLayout?.groups ?? []) for (const a of g.apps) ids.add(a.id);
	return (authUser?.apps ?? []).filter((a) => ids.has(a.id) && typeof a.registryVersion === 'number');
}

/** Props for {@link AppsCard}. */
interface IAppsCardProps {
	authUser: ConnectResult | null;
	listId: string;
	listName: string;
	/** How many people are on it. */
	people: number;
}

/**
 * A list's apps: Add app (a pick from your Desktop) and Remove, for those
 * who may change the list; the list alone for everyone else.
 *
 * @param props - See {@link IAppsCardProps}.
 * @returns The card.
 */
const AppsCard: React.FC<IAppsCardProps> = ({ authUser, listId, listName, people }) => {
	const target = useMemo(() => shareTargets(authUser).find((t) => (listId === EVERYONE ? t.everyone : t.id === listId)), [authUser, listId]);
	const [added, setAdded] = useState<string[]>([]);
	const [gone, setGone] = useState<string[]>([]);
	const [picking, setPicking] = useState(false);
	const [busy, setBusy] = useState(false);
	const all = authUser?.apps ?? [];
	const items = [...appsOfList(authUser, listId), ...all.filter((a) => added.includes(a.id))].filter((a, i, list) => !gone.includes(a.id) && list.findIndex((b) => b.id === a.id) === i);
	const choices = myDesktopApps(authUser).filter((a) => !items.some((b) => b.id === a.id));
	const everyone = listId === EVERYONE;
	const ws = authUser?.organization?.name ?? 'the workspace';
	const client = ConnectionManager.getInstance().getClient();

	/** Puts an app on the list. */
	const add = async (app: IListApp): Promise<void> => {
		if (!target || !client || typeof app.registryVersion !== 'number') return;
		setBusy(true);
		if (await attempt(() => client.publishApp(app.id, app.registryVersion as number, target.audience), `${app.name} is on ${listName} now.`)) {
			setAdded([...added, app.id]);
			setGone(gone.filter((x) => x !== app.id));
		}
		setBusy(false);
	};

	/** Takes an app off the list. */
	const remove = async (app: IListApp): Promise<void> => {
		if (!target || !client) return;
		setBusy(true);
		if (await attempt(() => client.removeAppPublish(app.id, target.audience), `${app.name} is off ${listName}.`)) {
			setGone([...gone, app.id]);
			setAdded(added.filter((x) => x !== app.id));
		}
		setBusy(false);
	};

	const note = everyone ? `Everyone in ${ws} gets these on their Desktop, new people too.` : people ? `Everyone on ${listName} gets these on their Desktop.` : `No one is on ${listName} yet. People who join get these.`;
	return (
		<div className="rr-set-card">
			<div className="rr-set-card-head">
				<h4>
					Apps <QuietCount n={items.length} />
				</h4>
				{target && (
					<button type="button" className="rr-set-btn" aria-expanded={picking} disabled={picking} onClick={() => setPicking(true)}>
						<Plus size={14} aria-hidden="true" />
						Add app
					</button>
				)}
			</div>
			<p className="rr-set-note">{note}</p>
			{picking && (
				<div role="group" aria-label={`Add an app to ${listName}`} style={{ paddingBottom: 14 }}>
					<p className="rr-set-note">From your Desktop</p>
					{choices.length ? (
						choices.map((a) => (
							<div key={a.id} className="rr-set-row">
								<span className="rr-set-app-ic" aria-hidden="true">
									<TileIcon size={32} src={a.icon} />
								</span>
								<div className="rr-set-row-main">
									<b>{a.name}</b>
									{a.description && <span>{a.description}</span>}
								</div>
								<button type="button" className="rr-set-btn" disabled={busy} aria-label={`Add ${a.name} to ${listName}`} onClick={() => void add(a)}>
									Add
								</button>
							</div>
						))
					) : (
						<p className="rr-set-empty">Everything on your Desktop is already here.</p>
					)}
					<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
						<button type="button" className="rr-set-btn" onClick={() => setPicking(false)}>
							Done
						</button>
					</div>
				</div>
			)}
			{items.length === 0 && !picking && <p className="rr-set-empty">{`No apps on this ${everyone ? 'list' : 'team'} yet.`}</p>}
			{/* In their own list, so the first app keeps its rule under the note */}
			<div>
				{items.map((a) => (
					<div key={a.id} className="rr-set-row">
						<span className="rr-set-app-ic" aria-hidden="true">
							<TileIcon size={32} src={a.icon} />
						</span>
						<div className="rr-set-row-main">
							<b>{a.name}</b>
							{a.description && <span>{a.description}</span>}
						</div>
						{target && (
							<button type="button" className="rr-set-btn is-quiet" disabled={busy} aria-label={`Remove ${a.name} from ${listName}`} onClick={() => void remove(a)}>
								Remove
							</button>
						)}
					</div>
				))}
			</div>
			{!target && <p className="rr-set-note">{everyone ? 'Only workspace admins change this list.' : 'Only people with permission change this list.'}</p>}
		</div>
	);
};

// =============================================================================
// PEOPLE
// =============================================================================

/** Props for {@link PeoplePane}. */
export interface IPeoplePaneProps {
	members: MemberRecord[];
	teams: TeamRecord[];
	authUser: ConnectResult | null;
	isOrgAdmin: boolean;
	onInviteMember: (params: { email: string; givenName: string; familyName: string; role: string; teamAssignments?: Array<{ teamId: string; permissions: string[] }>; devTeamId?: string }) => Promise<void>;
	onRemoveMember: (userId: string) => Promise<void>;
	onResendInvite: (userId: string) => Promise<void>;
	onUpdateMemberRole: (userId: string, role: string) => Promise<void>;
	/** Opens another Settings section (a team chip opens Teams). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

/** The shape of an email address, checked before the server sees it. */
const EMAIL_RE = /^[^\s@]+@[^\s@.]+(\.[^\s@.]+)+$/;

/**
 * An invite's sent day, "3 Dec".
 *
 * @param iso - When it was sent.
 * @returns The day, or ''.
 */
function sentDay(iso: string | null | undefined): string {
	if (!iso) return '';
	const d = new Date(iso);
	return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

/**
 * Settings > Workspace > People.
 *
 * @param props - See {@link IPeoplePaneProps}.
 * @returns The pane.
 */
export const PeoplePane: React.FC<IPeoplePaneProps> = ({ members, teams, authUser, isOrgAdmin, onInviteMember, onRemoveMember, onResendInvite, onUpdateMemberRole, onNavigateSection }) => {
	injectSettingsStyles();
	const me = authUser?.userId ?? '';
	const ws = authUser?.organization?.name ?? 'the workspace';
	const defaultId = authUser?.organization?.defaultDevTeamId ?? null;
	const [inviting, setInviting] = useState(false);
	const [removing, setRemoving] = useState<string | null>(null);
	const [sent, setSent] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const byName = (a: MemberRecord, b: MemberRecord): number => (b.userId === me ? 1 : 0) - (a.userId === me ? 1 : 0) || a.displayName.localeCompare(b.displayName);
	const joined = members.filter((m) => m.status !== 'pending').sort(byName);
	const invited = members.filter((m) => m.status === 'pending').sort(byName);

	/** Sends an invite again; the button says Sent for a moment. */
	const resend = async (m: MemberRecord): Promise<void> => {
		if (await attempt(() => onResendInvite(m.userId), `Invite sent again to ${m.email}.`)) {
			setSent(m.userId);
			setTimeout(() => setSent((s) => (s === m.userId ? null : s)), 2000);
		}
	};

	/** Removes someone from the workspace (or cancels their invite). */
	const remove = async (m: MemberRecord, invite: boolean): Promise<void> => {
		setBusy(true);
		await attempt(() => onRemoveMember(m.userId), invite ? `Cancelled the invite to ${m.email}.` : `${m.displayName || m.email} is no longer in ${ws}.`);
		setRemoving(null);
		setBusy(false);
	};

	/** A person's teams as chips: two, then +N. */
	const chips = (m: MemberRecord): React.ReactNode => {
		const ts = m.teams ?? [];
		if (!ts.length) return null;
		return (
			<span className="rr-set-chips">
				{ts.slice(0, 2).map((t) => (
					<button key={t.id} type="button" className="rr-set-chip" onClick={() => onNavigateSection?.('workspace:teams')}>
						{t.name}
					</button>
				))}
				{ts.length > 2 && (
					<span className="rr-set-chip is-more" title={ts.slice(2).map((t) => t.name).join(', ')}>
						+{ts.length - 2}
					</span>
				)}
			</span>
		);
	};

	return (
		<div className="rr-set-stack">
			<div className="rr-set-card">
				<div className="rr-set-card-head">
					<h4>
						In the workspace <QuietCount n={joined.length} />
					</h4>
					{isOrgAdmin ? (
						<button type="button" className="rr-set-btn is-ink" aria-expanded={inviting} disabled={inviting} onClick={() => setInviting(true)}>
							<UserPlus size={14} aria-hidden="true" />
							Invite people
						</button>
					) : (
						<span className="rr-set-note" style={{ margin: 0 }}>
							Only workspace admins can invite.
						</span>
					)}
				</div>
				{inviting && <InviteForm ws={ws} teams={teams} defaultId={defaultId} members={members} onInvite={onInviteMember} onClose={() => setInviting(false)} />}
				{joined.map((m) => {
					const isMe = m.userId === me;
					return (
						<React.Fragment key={m.userId}>
							<PersonRow name={m.displayName} email={isOrgAdmin || isMe ? m.email : ''} you={isMe} role={m.role === 'admin' ? 'Admin' : ''}>
								{chips(m)}
								{isOrgAdmin && !isMe && (
									<RowMenu
										label={`More for ${m.displayName || m.email}`}
										items={[
											{ label: m.role === 'admin' ? 'Make member' : 'Make workspace admin', onPick: () => void attempt(() => onUpdateMemberRole(m.userId, m.role === 'admin' ? 'member' : 'admin'), `${m.displayName || m.email} is ${m.role === 'admin' ? 'a member' : 'a workspace admin'} now.`) },
											{ label: 'Remove from workspace', onPick: () => setRemoving(m.userId) },
										]}
									/>
								)}
							</PersonRow>
							{removing === m.userId && (
								<div className="rr-set-person-ask">
									<Ask yes="Remove" busy={busy} onYes={() => void remove(m, false)} onNo={() => setRemoving(null)}>
										Remove <b>{m.displayName || m.email}</b> from {ws}? They lose its Desktop, its teams and what was shared with them.
									</Ask>
								</div>
							)}
						</React.Fragment>
					);
				})}
				{isOrgAdmin && joined.length === 1 && joined[0]?.userId === me && !invited.length && (
					<p className="rr-set-note" style={{ margin: '0 0 14px', paddingLeft: 44 }}>
						Invite people to share apps with them.
					</p>
				)}
			</div>
			{invited.length > 0 && (
				<div className="rr-set-card">
					<div className="rr-set-card-head">
						<h4>
							Invited <QuietCount n={invited.length} />
						</h4>
					</div>
					{invited.map((m) => {
						const day = sentDay(m.createdAt);
						return (
							<PersonRow key={m.userId} name={m.displayName || m.email} email={isOrgAdmin ? `${m.email}${day ? `, sent ${day}` : ''}` : day ? `Invited ${day}` : ''} invited>
								{isOrgAdmin && (
									<span className="rr-set-pacts">
										{sent === m.userId ? (
											<span className="rr-set-note" style={{ margin: 0, lineHeight: '28px' }}>
												Sent
											</span>
										) : (
											<button type="button" className="rr-set-btn is-quiet" aria-label={`Resend the invite to ${m.email}`} onClick={() => void resend(m)}>
												Resend
											</button>
										)}
										<button type="button" className="rr-set-btn is-quiet" disabled={busy} aria-label={`Cancel the invite to ${m.email}`} onClick={() => void remove(m, true)}>
											Cancel invite
										</button>
									</span>
								)}
							</PersonRow>
						);
					})}
				</div>
			)}
		</div>
	);
};

/** Props for {@link InviteForm}. */
interface IInviteFormProps {
	ws: string;
	teams: TeamRecord[];
	defaultId: string | null;
	members: MemberRecord[];
	onInvite: IPeoplePaneProps['onInviteMember'];
	onClose: () => void;
}

/**
 * The invite form: an email and a name, the teams they join (the default
 * team ticked to start) and their role.
 *
 * @param props - See {@link IInviteFormProps}.
 * @returns The form.
 */
const InviteForm: React.FC<IInviteFormProps> = ({ ws, teams, defaultId, members, onInvite, onClose }) => {
	const [email, setEmail] = useState('');
	const [name, setName] = useState('');
	const [picked, setPicked] = useState<string[]>(() => (defaultId && teams.some((t) => t.id === defaultId) ? [defaultId] : teams[0] ? [teams[0].id] : []));
	const [role, setRole] = useState<'member' | 'admin'>('member');
	const [error, setError] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	/** Checks the form, then sends the invite. */
	const submit = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		const address = email.trim().toLowerCase();
		const who = name.trim().replace(/\s+/g, ' ');
		const there = members.find((m) => m.email.toLowerCase() === address);
		if (!address) return setError('Add their email.');
		if (!EMAIL_RE.test(address)) return setError('That email does not look right.');
		if (there) return setError(there.status === 'pending' ? 'Already invited.' : `${there.displayName || there.email} is already in ${ws}.`);
		if (!who) return setError('Add their name.');
		if (teams.length && !picked.length) return setError('Pick at least one team.');
		const [givenName = '', ...rest] = who.split(' ');
		setBusy(true);
		setError(null);
		try {
			await onInvite({ email: address, givenName, familyName: rest.join(' '), role, teamAssignments: picked.map((teamId) => ({ teamId, permissions: TEAM_PERMS })), ...(picked[0] ? { devTeamId: picked[0] } : {}) });
			showToast(`Invite sent to ${address}.`);
			onClose();
		} catch (err) {
			setError(err instanceof Error && err.message ? err.message : 'That invite did not go. Try again.');
		} finally {
			setBusy(false);
		}
	};

	return (
		<form className="rr-set-form" style={{ borderTop: '1px solid var(--rr-border)' }} onSubmit={(e) => void submit(e)} noValidate aria-label={`Invite people to ${ws}`}>
			<p className="rr-set-note" style={{ margin: 0 }}>
				Someone who already has a RocketRide account joins straight away. Anyone else gets an email.
			</p>
			<label className="rr-set-field">
				<span>Email</span>
				<input className="rr-set-input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" autoComplete="off" spellCheck={false} maxLength={254} autoFocus />
			</label>
			<label className="rr-set-field">
				<span>Name</span>
				<input className="rr-set-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Their name" autoComplete="off" maxLength={60} />
			</label>
			{teams.length > 0 && (
				<fieldset className="rr-set-field is-group">
					<legend>Teams</legend>
					<div className="rr-set-pick">
						{teams.map((t) => (
							<label key={t.id}>
								<input type="checkbox" checked={picked.includes(t.id)} onChange={(e) => setPicked(e.target.checked ? [...picked, t.id] : picked.filter((x) => x !== t.id))} />
								<span>{t.name}</span>
							</label>
						))}
					</div>
				</fieldset>
			)}
			<fieldset className="rr-set-field is-group">
				<legend>Role</legend>
				<div className="rr-set-pick">
					<label>
						<input type="radio" name="rr-invite-role" checked={role === 'member'} onChange={() => setRole('member')} />
						<span>Member</span>
					</label>
					<label>
						<input type="radio" name="rr-invite-role" checked={role === 'admin'} onChange={() => setRole('admin')} />
						<span>Workspace admin</span>
					</label>
				</div>
			</fieldset>
			{error && (
				<p className="rr-set-error" role="alert" style={{ margin: 0 }}>
					{error}
				</p>
			)}
			<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
				<button type="button" className="rr-set-btn" onClick={onClose} disabled={busy}>
					Cancel
				</button>
				<button type="submit" className="rr-set-btn is-ink" disabled={busy}>
					Invite to workspace
				</button>
			</div>
		</form>
	);
};
