// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TeamsPanel: the workspace's teams.
 *
 * The workspace's card with each team (its name, "(default)", who is on it)
 * opening the team's own page, "+ New team" for workspace admins, and "How
 * teams work" under it. A team's page: its people (Add people, Permissions,
 * Remove, which asks first) and, when the server takes app requests, its
 * apps (Add app from your Desktop, Remove) and the whole workspace's page,
 * "Everyone", for its admins.
 *
 * Drawn with the Settings classes. The changes go through the account
 * provider's calls; a team's apps change through the app's publish targets,
 * as Share does on the Desktop.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { ChevronRight, Plus, UserPlus } from 'lucide-react';
import { Ask, CardTitle, QuietCount, RowMenu } from '../../../components/settings/SettingsParts';
import { setSettingsDeep } from '../../../components/settings/settingsDeep';
import { showToast } from '../../../components/toast/Toast';
import { ConnectionManager } from '../../../connection/connection';
import { shareTargets } from '../../tiles/teamShare';
import { TileIcon } from '../../tiles/TileIcon';
import { requestsOn } from '../../requests/requestRule';
import type { ConnectResult, MemberRecord, TeamDetail, TeamRecord } from '../types';
import { DEFAULT_TEAM_PERMS, PermGrid, PersonRow, attempt } from './shared';
import { InputField } from '../../../components/input-field/InputField';
import { ToggleGroup } from '../../../components/toggle-group/ToggleGroup';
import { Button } from '../../../components/button/Button';
import { Card } from '../../../components/card/Card';

// =============================================================================
// RULES (pure)
// =============================================================================

/** The id of the whole workspace's own page. */
const EVERYONE = '@org';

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
 * Whether a team is someone's only team. An active member whose only team
 * this is joins the default team when they leave it (or it is deleted); a
 * pending invitee is not moved.
 *
 * @param member - The person.
 * @param teamId - The team.
 * @returns True when it is their one team.
 */
function onlyOn(member: MemberRecord, teamId: string): boolean {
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

// =============================================================================
// TEAMS
// =============================================================================

/** Props accepted by the TeamsPanel component. */
export interface TeamsPanelProps {
	/** Every team in the workspace. */
	teams: TeamRecord[];
	/** Everyone in the workspace; a team's people are read from their teams. */
	members: MemberRecord[];
	/** The open team's detail (its people's permissions), or null. */
	teamDetail: TeamDetail | null;
	/** The signed-in person. */
	profile: ConnectResult | null;
	/** True when the current user has org.admin permissions. */
	isOrgAdmin: boolean;
	/** Loads a team's detail when its page opens. */
	onLoadTeamDetail: (teamId: string) => void;
	/** Creates a team. */
	onCreateTeam: (name: string) => Promise<void>;
	/** Deletes a team. */
	onDeleteTeam: (teamId: string) => Promise<void>;
	/** Adds someone to a team. */
	onAddTeamMember: (params: { teamId: string; userId: string; permissions: string[] }) => Promise<void>;
	/** Changes someone's permissions on a team. */
	onEditTeamMemberPerms: (params: { teamId: string; userId: string; permissions: string[] }) => Promise<void>;
	/** Takes someone off a team. */
	onRemoveTeamMember: (params: { teamId: string; userId: string }) => Promise<void>;
	/** Opens another Settings section (How teams work links to Workspaces). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

/**
 * The teams: the list, or one team's page.
 *
 * @param props - See {@link TeamsPanelProps}.
 * @returns The panel.
 */
export const TeamsPanel: React.FC<TeamsPanelProps> = (props) => {
	const { teams, members, profile, isOrgAdmin, onCreateTeam, onLoadTeamDetail, onNavigateSection } = props;
	const [open, setOpen] = useState<string | null>(null);
	const [naming, setNaming] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const org = profile?.organization ?? null;
	const defaultId = org?.defaultDevTeamId ?? null;
	const joined = members.filter((m) => m.status !== 'pending');
	// Team and Everyone app lists read the tiles' team and workspace marks, which exist only when the layout pushes
	const pushes = requestsOn(profile);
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

	if (open === EVERYONE && showEveryone) return <EveryonePage profile={profile} members={members} />;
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
			<Card
				header={<CardTitle>{org?.name ?? 'Teams'}</CardTitle>}
				headerActions={
					isOrgAdmin && (
						<Button variant="primary" aria-expanded={naming !== null} disabled={naming !== null} onClick={() => setNaming('')}>
							<Plus size={14} aria-hidden="true" />
							New team
						</Button>
					)
				}
			>
				{naming !== null && (
					<form className="rr-set-inline" onSubmit={(e) => void create(e)} noValidate>
						<InputField
							invalid={Boolean(error)}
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
						<Button type="submit" variant="primary" disabled={busy}>
							Create
						</Button>
						<Button
							variant="ghost"
							onClick={() => {
								setNaming(null);
								setError(null);
							}}
						>
							Cancel
						</Button>
					</form>
				)}
				{error && naming !== null && (
					<p className="rr-set-error" role="alert">
						{error}
					</p>
				)}
				<div>
					{/* Raw buttons: a card row that opens a page; the shell has no navigating list row (commonStyles.listRow is a compact tree row) */}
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
			</Card>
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
							// Raw button: the shell has no inline text-link control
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
interface ITeamPageProps extends TeamsPanelProps {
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
const TeamPage: React.FC<ITeamPageProps> = ({ team, teams, members, teamDetail, profile, isOrgAdmin, defaultId, onDeleteTeam, onAddTeamMember, onEditTeamMemberPerms, onRemoveTeamMember, onGone }) => {
	const me = profile?.userId ?? '';
	const myTeam = profile?.organization?.teams?.find((t) => t.id === team.id);
	const canAdd = isOrgAdmin || (myTeam?.permissions?.includes('team.admin') ?? false);
	const detail = teamDetail?.id === team.id ? teamDetail : null;
	// You first, then by name
	const on = peopleOn(members, team.id).sort((a, b) => (b.userId === me ? 1 : 0) - (a.userId === me ? 1 : 0));
	const isDefault = team.id === defaultId;
	const [adding, setAdding] = useState<string[] | null>(null);
	const [removing, setRemoving] = useState<string | null>(null);
	const [editing, setEditing] = useState<{ userId: string; perms: string[] } | null>(null);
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
			if (await attempt(() => onAddTeamMember({ teamId: team.id, userId: id, permissions: DEFAULT_TEAM_PERMS }), '')) names.push((p?.displayName || p?.email || '').split(/\s+/)[0] ?? '');
		}
		if (names.length) showToast(`${nameList(names)} ${names.length === 1 ? 'is' : 'are'} on ${team.name} now.`);
		setAdding(null);
		setBusy(false);
	};

	/** Takes someone off the team. */
	const remove = async (p: MemberRecord): Promise<void> => {
		setBusy(true);
		await attempt(() => onRemoveTeamMember({ teamId: team.id, userId: p.userId }), `${p.displayName || p.email} is off ${team.name}.`);
		setRemoving(null);
		setBusy(false);
	};

	/** Saves someone's permissions on the team. */
	const savePerms = async (p: MemberRecord, permissions: string[]): Promise<void> => {
		setBusy(true);
		if (await attempt(() => onEditTeamMemberPerms({ teamId: team.id, userId: p.userId, permissions }), `Saved ${p.displayName || p.email}'s permissions on ${team.name}.`)) setEditing(null);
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
	// Who the server moves to the default team when this one goes: active members only; a pending invitee is not moved
	const moving = isDefault || !defaultId ? [] : members.filter((m) => m.status !== 'pending' && onlyOn(m, team.id));
	return (
		<div className="rr-set-stack">
			<Card>
				<div className="rr-set-card-head">
					<h4 tabIndex={-1}>
						<TeamName name={team.name} isDefault={isDefault} /> <QuietCount n={on.length} />
					</h4>
					{(canAdd || isOrgAdmin) && (
						<span className="rr-set-btns">
							{canAdd && (
								<Button variant="secondary" aria-expanded={adding !== null} disabled={adding !== null} onClick={() => setAdding([])}>
									<UserPlus size={14} aria-hidden="true" />
									Add people
								</Button>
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
							<ToggleGroup
								multi
								wrap
								aria-label={`People to add to ${team.name}`}
								options={notOn.map((m) => ({ id: m.userId, label: m.displayName || m.email }))}
								values={adding}
								onToggle={(id) => setAdding(adding.includes(id) ? adding.filter((x) => x !== id) : [...adding, id])}
							/>
						) : (
							<p className="rr-set-empty">Everyone in the workspace is on {team.name}.</p>
						)}
						<div className="rr-set-actions">
							<Button variant="secondary" onClick={() => setAdding(null)}>Cancel</Button>
							<Button variant="primary" disabled={busy || !adding.length} onClick={() => void add()}>
								Add to {team.name}
							</Button>
						</div>
					</div>
				)}
				{on.length === 0 && <p className="rr-set-empty">No one is on this team yet.</p>}
				{on.map((p) => {
					const isMe = p.userId === me;
					const perms = detail?.members.find((d) => d.userId === p.userId)?.permissions;
					const admin = perms?.includes('team.admin') ?? false;
					const last = onlyOn(p, team.id);
					return (
						<React.Fragment key={p.userId}>
							<PersonRow name={p.displayName} email={isOrgAdmin || isMe ? p.email : ''} you={isMe} role={isOrgAdmin && admin ? 'Team admin' : ''}>
								{canAdd && !isMe && (
									<span className="rr-set-pacts">
										{perms && (
											<Button
												variant="ghost"
												aria-expanded={editing?.userId === p.userId}
												aria-label={`${p.displayName}'s permissions on ${team.name}`}
												onClick={() => {
													setRemoving(null);
													setEditing({ userId: p.userId, perms });
												}}
											>
												Permissions
											</Button>
										)}
										<Button
											variant="ghost"
											aria-expanded={removing === p.userId}
											aria-label={`Remove ${p.displayName} from ${team.name}`}
											onClick={() => {
												setEditing(null);
												setRemoving(p.userId);
											}}
										>
											Remove
										</Button>
									</span>
								)}
							</PersonRow>
							{editing?.userId === p.userId && (
								<div className="rr-set-person-ask">
									<div className="rr-set-form" role="group" aria-label={`${p.displayName}'s permissions on ${team.name}`}>
										<PermGrid autoFocus value={editing.perms} onChange={(next) => setEditing({ userId: p.userId, perms: next })} />
										<div className="rr-set-actions">
											<Button variant="secondary" onClick={() => setEditing(null)} disabled={busy}>
												Cancel
											</Button>
											<Button variant="primary" disabled={busy || !editing.perms.length} onClick={() => void savePerms(p, editing.perms)}>
												Save
											</Button>
										</div>
									</div>
								</div>
							)}
							{removing === p.userId && (
								<div className="rr-set-person-ask">
									{last && isDefault ? (
										<Ask onNo={() => setRemoving(null)}>
											{p.displayName} is only on {team.name}, the default team. Everyone needs a team: add them to another team first.
										</Ask>
									) : (
										<Ask yes="Remove" busy={busy} onYes={() => void remove(p)} onNo={() => setRemoving(null)}>
											Remove <b>{p.displayName}</b> from {team.name}? Apps they have only from {team.name} leave their Desktop.
											{last && defaultId ? ` It is their only team, so they join ${defaultName}, the default team.` : ''}
										</Ask>
									)}
								</div>
							)}
						</React.Fragment>
					);
				})}
			</Card>
			{/* Same gate as Everyone: no push, no team marks to list */}
			{requestsOn(profile) && on.some((p) => p.userId === me) && <AppsCard profile={profile} listId={team.id} listName={team.name} people={on.length} />}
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
const EveryonePage: React.FC<{ profile: ConnectResult | null; members: MemberRecord[] }> = ({ profile, members }) => (
	<div className="rr-set-stack">
		<AppsCard profile={profile} listId={EVERYONE} listName="Everyone" people={members.filter((m) => m.status !== 'pending').length} />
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
 * @param profile - The sign-in reply.
 * @param listId - A team's id, or {@link EVERYONE}.
 * @returns The apps.
 */
function appsOfList(profile: ConnectResult | null, listId: string): IListApp[] {
	const mark = listId === EVERYONE ? 'org' : `team:${listId}`;
	const ids = new Set<string>();
	for (const g of profile?.desktopLayout?.groups ?? []) for (const a of g.apps) if (a.by.includes(mark)) ids.add(a.id);
	return (profile?.apps ?? []).filter((a) => ids.has(a.id));
}

/**
 * The apps on this person's own Desktop that they put there.
 *
 * @param profile - The sign-in reply.
 * @returns The apps.
 */
function myDesktopApps(profile: ConnectResult | null): IListApp[] {
	const ids = new Set<string>();
	for (const g of profile?.desktopLayout?.groups ?? []) for (const a of g.apps) ids.add(a.id);
	return (profile?.apps ?? []).filter((a) => ids.has(a.id) && typeof a.registryVersion === 'number');
}

/** Props for {@link AppsCard}. */
interface IAppsCardProps {
	profile: ConnectResult | null;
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
const AppsCard: React.FC<IAppsCardProps> = ({ profile, listId, listName, people }) => {
	const target = useMemo(() => shareTargets(profile).find((t) => (listId === EVERYONE ? t.everyone : t.id === listId)), [profile, listId]);
	const [added, setAdded] = useState<string[]>([]);
	const [gone, setGone] = useState<string[]>([]);
	const [picking, setPicking] = useState(false);
	const [busy, setBusy] = useState(false);
	const all = profile?.apps ?? [];
	const items = [...appsOfList(profile, listId), ...all.filter((a) => added.includes(a.id))].filter((a, i, list) => !gone.includes(a.id) && list.findIndex((b) => b.id === a.id) === i);
	const choices = myDesktopApps(profile).filter((a) => !items.some((b) => b.id === a.id));
	const everyone = listId === EVERYONE;
	const ws = profile?.organization?.name ?? 'the workspace';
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
		<Card
			header={
				<CardTitle>
					Apps <QuietCount n={items.length} />
				</CardTitle>
			}
			headerActions={
				target ? (
					<Button variant="secondary" aria-expanded={picking} disabled={picking} onClick={() => setPicking(true)}>
						<Plus size={14} aria-hidden="true" />
						Add app
					</Button>
				) : null
			}
		>
			<p className="rr-set-note">{note}</p>
			{picking && (
				<div className="rr-set-picker" role="group" aria-label={`Add an app to ${listName}`}>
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
								<Button variant="secondary" disabled={busy} aria-label={`Add ${a.name} to ${listName}`} onClick={() => void add(a)}>
									Add
								</Button>
							</div>
						))
					) : (
						<p className="rr-set-empty">Everything on your Desktop is already here.</p>
					)}
					<div className="rr-set-actions">
						<Button variant="secondary" onClick={() => setPicking(false)}>Done</Button>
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
							<Button variant="ghost" disabled={busy} aria-label={`Remove ${a.name} from ${listName}`} onClick={() => void remove(a)}>
								Remove
							</Button>
						)}
					</div>
				))}
			</div>
			{!target && <p className="rr-set-note">{everyone ? 'Only workspace admins change this list.' : 'Only people with permission change this list.'}</p>}
		</Card>
	);
};
