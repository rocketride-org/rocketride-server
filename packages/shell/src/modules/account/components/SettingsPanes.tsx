// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS PANES: Profile and the Workspace group, in the Settings look
// =============================================================================
//
// The account panes Settings shows: Profile (your name and email, the
// workspace showing, sign out) and the Workspace group's Workspaces, Teams
// and People. Teams and People hold the existing team and member panels;
// Workspaces lists every workspace you belong to, with switching, renaming,
// leaving, deleting and adding one. Drawn with the Settings classes
// (components/settings/settingsStyles), so each host's theme shows through.
// =============================================================================

import React, { useState } from 'react';
import { Check, Plus } from 'lucide-react';
import { Ask, RowMenu, type IRowMenuItem } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import { ConnectionManager } from '../../../connection/connection';
import { isInVSCode } from '../../../themes/vscode';
import type { ConnectResult, ProfileUpdate } from '../types';
import { initials } from './shared';

// =============================================================================
// SHARED
// =============================================================================

/** The workspaces a person belongs to and the one showing. */
function workspacesOf(profile: ConnectResult | null, authUser: ConnectResult | null): { list: NonNullable<ConnectResult['memberships']>; currentId: string | undefined } {
	const org = profile?.organization ?? authUser?.organization ?? null;
	const list = profile?.memberships ?? authUser?.memberships ?? (org ? [org] : []);
	return { list, currentId: profile?.defaultOrgId ?? authUser?.defaultOrgId ?? org?.id };
}

/** A workspace's mark: its first letter on a small ink square. */
const WorkspaceMark: React.FC<{ name: string }> = ({ name }) => (
	<span aria-hidden="true" style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none', width: 20, height: 20, marginRight: 8, borderRadius: 5, background: 'var(--rr-text-primary)', color: 'var(--rr-bg-default)', fontSize: 11, fontWeight: 700 }}>
		{(name.trim()[0] ?? '?').toUpperCase()}
	</span>
);

/** "Current" with a tick, where a button would be. */
const CurrentMark: React.FC = () => (
	<span className="rr-set-note" style={{ display: 'inline-flex', alignItems: 'center', margin: 0 }}>
		<Check size={12} style={{ marginRight: 4 }} />
		Current
	</span>
);

// =============================================================================
// PROFILE
// =============================================================================

/** Props for {@link ProfilePane}. */
export interface IProfilePaneProps {
	profile: ConnectResult | null;
	authUser: ConnectResult | null;
	/** Saves the person's details. */
	onSave: (fields: ProfileUpdate) => Promise<void>;
	/** Opens another Settings section (Manage goes to Workspaces). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

/**
 * Settings > Account > Profile: a face, the Name and Email card, the
 * workspace showing, and Sign out.
 *
 * @param props - See {@link IProfilePaneProps}.
 * @returns The pane.
 */
export const ProfilePane: React.FC<IProfilePaneProps> = ({ profile, authUser, onSave, onNavigateSection }) => {
	injectSettingsStyles();
	// Sign out goes through the shell's own flow; the editor signs out its own way
	const onLogout = isInVSCode() ? null : () => ConnectionManager.getInstance().emit('shell:logoutRequest', {});
	const who = profile ?? authUser;
	const savedName = who?.displayName ?? '';
	const email = who?.email ?? '';
	const [name, setName] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const { list, currentId } = workspacesOf(profile, authUser);
	const current = list.find((w) => w.id === currentId) ?? list[0];

	// Name edits show Cancel and Save; Save sends every field as it is now
	const edited = name !== null && name.trim() !== savedName;
	const handleSave = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		if (!edited || !who || saving) return;
		if (!name?.trim()) {
			setError('Add your name.');
			return;
		}
		setSaving(true);
		setError(null);
		try {
			await onSave({ displayName: name.trim(), preferredUsername: who.preferredUsername ?? '', givenName: who.givenName ?? '', familyName: who.familyName ?? '', email: who.email ?? '', phoneNumber: who.phoneNumber ?? '', locale: who.locale ?? '' });
			setName(null);
		} catch (err) {
			setError(err instanceof Error ? err.message : 'That could not be saved. Try again.');
		} finally {
			setSaving(false);
		}
	};

	return (
		<div className="rr-set-stack">
			{/* The face: initials, name, email */}
			<div style={{ display: 'flex', alignItems: 'center' }}>
				<span aria-hidden="true" style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none', width: 56, height: 56, marginRight: 16, borderRadius: '50%', background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-text-primary)', fontSize: 18, fontWeight: 700 }}>
					{initials(savedName, email)}
				</span>
				<div style={{ minWidth: 0 }}>
					<b style={{ display: 'block', fontSize: 18, fontWeight: 700, lineHeight: 1.3, letterSpacing: '-0.3px' }}>{savedName || email}</b>
					<span style={{ color: 'var(--rr-text-secondary)' }}>{email}</span>
				</div>
			</div>

			{/* Name and email */}
			<div className="rr-set-card">
				<form className="rr-set-form" onSubmit={handleSave} noValidate>
					<label className="rr-set-field">
						<span>Name</span>
						<input
							className={`rr-set-input${error ? ' is-error' : ''}`}
							value={name ?? savedName}
							onChange={(e) => {
								setName(e.target.value);
								setError(null);
							}}
							autoComplete="name"
							spellCheck={false}
						/>
						{error && <p className="rr-set-error">{error}</p>}
					</label>
					<label className="rr-set-field">
						<span>Email</span>
						<input className="rr-set-input" value={email} readOnly aria-readonly="true" style={who?.emailVerified ? { paddingRight: 90 } : undefined} />
						{who?.emailVerified && (
							<em className="rr-set-note" style={{ position: 'absolute', right: 10, bottom: 9, margin: 0, display: 'inline-flex', alignItems: 'center', fontStyle: 'normal' }}>
								<Check size={12} style={{ marginRight: 4 }} />
								Verified
							</em>
						)}
					</label>
					{edited && (
						<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
							<button type="button" className="rr-set-btn" onClick={() => setName(null)} disabled={saving}>
								Cancel
							</button>
							<button type="submit" className="rr-set-btn is-ink" disabled={saving}>
								Save
							</button>
						</div>
					)}
				</form>
			</div>

			{/* The workspace showing */}
			{current && (
				<div className="rr-set-card">
					<h4>Workspaces</h4>
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>{current.name}</b>
							<span>Showing now. {list.length > 1 ? `You belong to ${list.length} workspaces.` : 'Your only workspace.'}</span>
						</div>
						{onNavigateSection && (
							<button type="button" className="rr-set-btn" onClick={() => onNavigateSection(WORKSPACES_SECTION_ID)}>
								Manage
							</button>
						)}
					</div>
				</div>
			)}

			{/* Sign out */}
			{onLogout && (
				<div className="rr-set-card">
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>Sign out</b>
							<span>On this device only.</span>
						</div>
						<button type="button" className="rr-set-btn" onClick={onLogout}>
							Sign out
						</button>
					</div>
				</div>
			)}
		</div>
	);
};

// =============================================================================
// WORKSPACES
// =============================================================================

/** The Workspaces section's id. Fixed: other screens link to it. */
export const WORKSPACES_SECTION_ID = 'workspace:workspaces';

/** Why Leave is off for a workspace's last admin. */
const LAST_ADMIN = 'You are the only admin here. Make someone else an admin first.';

/** Props for {@link WorkspacesPane}. */
export interface IWorkspacesPaneProps {
	profile: ConnectResult | null;
	authUser: ConnectResult | null;
	/** Switches to a workspace. */
	onSwitch: (orgId: string) => Promise<void>;
	/** Renames a workspace the person administers. */
	onRename: (orgId: string, name: string) => Promise<void>;
	/** Adds a workspace (the server moves the person into it). */
	onCreate?: ((name: string) => Promise<void>) | undefined;
	/** Leaves a workspace. */
	onLeave?: ((orgId: string) => Promise<void>) | undefined;
	/** Deletes a workspace the person administers. */
	onDelete?: ((orgId: string) => Promise<void>) | undefined;
	/** Dry run for Delete: member count and a billing blocker. */
	onDeletePrecheck?: ((orgId: string) => Promise<{ members: number; subscriptionActive: boolean }>) | undefined;
}

/**
 * Settings > Workspace > Workspaces: every workspace the person belongs
 * to, with Switch, Rename, Leave and Delete, and Add workspace.
 *
 * @param props - See {@link IWorkspacesPaneProps}.
 * @returns The pane.
 */
export const WorkspacesPane: React.FC<IWorkspacesPaneProps> = ({ profile, authUser, onSwitch, onRename, onCreate, onLeave, onDelete, onDeletePrecheck }) => {
	injectSettingsStyles();
	const { list, currentId } = workspacesOf(profile, authUser);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
	const [adding, setAdding] = useState<string | null>(null);
	const [leaving, setLeaving] = useState<{ id: string; name: string } | null>(null);

	/** Runs one action, showing its error above the list. */
	const run = async (action: () => Promise<void>): Promise<void> => {
		setBusy(true);
		setError(null);
		try {
			await action();
		} catch (err) {
			setError(err instanceof Error ? err.message : 'That could not be changed. Try again.');
		} finally {
			setBusy(false);
		}
	};

	/** Deletes a workspace after its dry run and a confirm. */
	const deleteWorkspace = (orgId: string, name: string): Promise<void> =>
		run(async () => {
			if (!onDelete) return;
			let detail = '';
			if (onDeletePrecheck) {
				const pre = await onDeletePrecheck(orgId);
				if (pre.subscriptionActive) throw new Error('This workspace has an active subscription. Cancel it in Billing first.');
				detail = pre.members === 1 ? ' You are its only member.' : ` All ${pre.members} people lose access.`;
			}
			if (typeof window.confirm === 'function' && !window.confirm(`Delete ${name} for good?${detail} Everything in it goes, and this cannot be undone.`)) return;
			await onDelete(orgId);
		});

	return (
		<div className="rr-set-stack">
			<p className="rr-set-lead">Each workspace has its own Desktop, teams and bell. Switch to work in another one.</p>
			{error && (
				<p className="rr-set-error" role="alert" style={{ margin: '12px 0 0' }}>
					{error}
				</p>
			)}

			<div className="rr-set-card">
				{list.map((w) => {
					const admin = w.permissions?.includes('org.admin') ?? false;
					const isCurrent = w.id === currentId;
					if (renaming?.id === w.id) {
						return (
							<form
								key={w.id}
								className="rr-set-inline"
								style={{ borderTop: list[0] === w ? 0 : undefined }}
								onSubmit={(e) => {
									e.preventDefault();
									const next = renaming.name.trim();
									if (next) void run(async () => {
										await onRename(w.id, next);
										setRenaming(null);
									});
								}}
							>
								<input className="rr-set-input" value={renaming.name} onChange={(e) => setRenaming({ id: w.id, name: e.target.value })} aria-label="Workspace name" autoFocus />
								<button type="button" className="rr-set-btn" onClick={() => setRenaming(null)} disabled={busy}>
									Cancel
								</button>
								<button type="submit" className="rr-set-btn is-ink" disabled={busy || !renaming.name.trim()}>
									Save
								</button>
							</form>
						);
					}
					const items: IRowMenuItem[] = [];
					if (admin) items.push({ label: 'Rename', onPick: () => setRenaming({ id: w.id, name: w.name }) });
					if (onLeave) items.push({ label: 'Leave workspace', onPick: () => setLeaving({ id: w.id, name: w.name }), why: w.isLastAdmin ? LAST_ADMIN : undefined });
					if (admin && onDelete) items.push({ label: 'Delete workspace', onPick: () => void deleteWorkspace(w.id, w.name), divider: items.length > 0 });
					return (
						<React.Fragment key={w.id}>
							<div className="rr-set-row">
								<div className="rr-set-row-main">
									<b style={{ display: 'flex', alignItems: 'center', minWidth: 0 }}>
										<WorkspaceMark name={w.name} />
										<span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{w.name}</span>
									</b>
									<span>{isCurrent ? 'Showing now. Your Desktop opens here.' : admin ? 'Admin.' : 'Member.'}</span>
								</div>
								<div className="rr-set-btns">
									{isCurrent ? (
										<CurrentMark />
									) : (
										<button type="button" className="rr-set-btn" disabled={busy} onClick={() => void run(() => onSwitch(w.id))}>
											Switch
										</button>
									)}
									<RowMenu label={`More for ${w.name}`} items={items} />
								</div>
							</div>
							{leaving?.id === w.id && (
								<Ask
									yes="Leave"
									busy={busy}
									onYes={() => {
										const target = leaving;
										setLeaving(null);
										if (onLeave) void run(() => onLeave(target.id));
									}}
									onNo={() => setLeaving(null)}
								>
									Leave <b>{w.name}</b>? Its Desktop, its teams and what was shared with you there go from your account.{list.length === 1 ? ' It is your only workspace.' : ''}
								</Ask>
							)}
						</React.Fragment>
					);
				})}
			</div>

			{/* Add workspace: unfolds a name field under the list */}
			{onCreate &&
				(adding === null ? (
					<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
						<button type="button" className="rr-set-btn is-ink" onClick={() => setAdding('')}>
							<Plus size={14} />
							Add workspace
						</button>
					</div>
				) : (
					<div className="rr-set-card">
						<form
							className="rr-set-form"
							noValidate
							onSubmit={(e) => {
								e.preventDefault();
								const next = adding.trim();
								if (next) void run(async () => {
									await onCreate(next);
									setAdding(null);
								});
							}}
						>
							<label className="rr-set-field">
								<span>Workspace name</span>
								<input className="rr-set-input" value={adding} onChange={(e) => setAdding(e.target.value)} autoFocus />
							</label>
							<div className="rr-set-actions" style={{ paddingBottom: 0 }}>
								<button type="button" className="rr-set-btn" onClick={() => setAdding(null)} disabled={busy}>
									Cancel
								</button>
								<button type="submit" className="rr-set-btn is-ink" disabled={busy || !adding.trim()}>
									Add workspace
								</button>
							</div>
						</form>
					</div>
				))}

		</div>
	);
};

// =============================================================================
// TEAMS
// =============================================================================

/** The "How teams work" lines: what admins keep, and what a team means to a member. */
const HOW_ADMIN = [
	'Each team has a list of apps. Everyone on the team gets them on their Desktop.',
	'People with permission change a team’s list. Workspace admins change Everyone, the list for the whole workspace.',
	'Everyone is on a team. New people join the default team, unless you pick another.',
	'Take someone off their last team and they join the default team.',
	'Workspace admins change any team. Team admins add and remove people on their own.',
];
const HOW_MEMBER = [
	'Each team has a list of apps, and they are on your Desktop. Remove one and it stays off until the team adds it again.',
	'Workspace admins and team admins add and remove people.',
	'You can’t leave a team yourself. You can leave the workspace from Workspaces.',
];

/**
 * "How teams work": a quiet list under the teams.
 *
 * @param props - Whether the reader is a workspace admin.
 * @returns The list.
 */
export const TeamsHow: React.FC<{ admin: boolean }> = ({ admin }) => (
	<section aria-label="How teams work" style={{ color: 'var(--rr-text-secondary)', fontSize: 12, lineHeight: 1.45 }}>
		<p style={{ margin: '0 0 4px', fontWeight: 600 }}>How teams work</p>
		<ul style={{ margin: 0, paddingLeft: 18 }}>
			{(admin ? HOW_ADMIN : HOW_MEMBER).map((line) => (
				<li key={line}>{line}</li>
			))}
		</ul>
	</section>
);
