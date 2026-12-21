// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MembersPanel: the people in the workspace.
 *
 * Everyone in the workspace with their teams as chips, then who is
 * invited, with Invite people, Resend and Cancel invite for admins. A
 * person's "..." menu, for workspace admins and never on your own row,
 * makes them a workspace admin or a member, or removes them from the
 * workspace. Drawn with the Settings classes.
 */

import React, { useState } from 'react';
import { UserPlus } from 'lucide-react';
import { Ask, QuietCount, RowMenu } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import { showToast } from '../../../components/toast/Toast';
import type { ConnectResult, MemberRecord, TeamRecord } from '../types';
import { DEFAULT_TEAM_PERMS, PersonRow, attempt } from './shared';

// =============================================================================
// PROPS
// =============================================================================

/** Props accepted by the MembersPanel component. */
export interface MembersPanelProps {
	/** Everyone in the workspace, invited people too. */
	members: MemberRecord[];
	/** The workspace's teams, for the invite form. */
	teams: TeamRecord[];
	/** The signed-in person. */
	profile: ConnectResult | null;
	/** True when the current user has org.admin permissions. */
	isOrgAdmin: boolean;
	/** Invites someone. */
	onInviteMember: (params: { email: string; givenName: string; familyName: string; role: string; teamAssignments?: Array<{ teamId: string; permissions: string[] }>; devTeamId?: string }) => Promise<void>;
	/** Changes someone's workspace role ("admin" or "member"). */
	onUpdateMemberRole: (userId: string, role: string) => Promise<void>;
	/** Removes someone, or cancels their invite. */
	onRemoveMember: (userId: string) => Promise<void>;
	/** Sends an invite again. */
	onResendInvite: (userId: string) => Promise<void>;
	/** Opens another Settings section (a team chip opens Teams). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

// =============================================================================
// HELPERS
// =============================================================================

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

// =============================================================================
// MEMBERS PANEL
// =============================================================================

/**
 * The people in the workspace and who is invited.
 *
 * @param props - See {@link MembersPanelProps}.
 * @returns The panel.
 */
export const MembersPanel: React.FC<MembersPanelProps> = ({ members, teams, profile, isOrgAdmin, onInviteMember, onUpdateMemberRole, onRemoveMember, onResendInvite, onNavigateSection }) => {
	injectSettingsStyles();
	const me = profile?.userId ?? '';
	const ws = profile?.organization?.name ?? 'the workspace';
	const defaultId = profile?.organization?.defaultDevTeamId ?? null;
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

	/** Makes someone a workspace admin or a member. */
	const changeRole = (m: MemberRecord, role: 'admin' | 'member'): Promise<boolean> => attempt(() => onUpdateMemberRole(m.userId, role), `${m.displayName || m.email} is ${role === 'admin' ? 'a workspace admin' : 'a member'} now.`);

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
											m.role === 'admin' ? { label: 'Make member', onPick: () => void changeRole(m, 'member') } : { label: 'Make workspace admin', onPick: () => void changeRole(m, 'admin') },
											{ label: 'Remove from workspace', onPick: () => setRemoving(m.userId), divider: true },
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

// =============================================================================
// INVITE FORM
// =============================================================================

/** Props for {@link InviteForm}. */
interface IInviteFormProps {
	ws: string;
	teams: TeamRecord[];
	defaultId: string | null;
	members: MemberRecord[];
	onInvite: MembersPanelProps['onInviteMember'];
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
			await onInvite({ email: address, givenName, familyName: rest.join(' '), role, teamAssignments: picked.map((teamId) => ({ teamId, permissions: DEFAULT_TEAM_PERMS })), ...(picked[0] ? { devTeamId: picked[0] } : {}) });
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
