// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * OrganizationPanel: every workspace the person belongs to.
 *
 * Switch, Rename, Leave and Delete per workspace, and Add workspace. Drawn
 * with the Settings classes.
 */

import React, { useState } from 'react';
import { Check, Plus } from 'lucide-react';
import { Ask, RowMenu, type IRowMenuItem } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import type { ConnectResult } from '../types';

// =============================================================================
// HELPERS
// =============================================================================

/** The Workspaces section's id. Fixed: other screens link to it. */
export const WORKSPACES_SECTION_ID = 'workspace:workspaces';

/** The workspaces a person belongs to and the one showing. */
export function workspacesOf(profile: ConnectResult | null, authUser: ConnectResult | null): { list: NonNullable<ConnectResult['memberships']>; currentId: string | undefined } {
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
// ORGANIZATION PANEL
// =============================================================================

/** Why Leave is off for a workspace's last admin. */
const LAST_ADMIN = 'You are the only admin here. Make someone else an admin first.';

/** Props accepted by the OrganizationPanel component. */
export interface OrganizationPanelProps {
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
 * Every workspace the person belongs to, with Switch, Rename, Leave and
 * Delete, and Add workspace.
 *
 * @param props - See {@link OrganizationPanelProps}.
 * @returns The panel.
 */
export const OrganizationPanel: React.FC<OrganizationPanelProps> = ({ profile, authUser, onSwitch, onRename, onCreate, onLeave, onDelete, onDeletePrecheck }) => {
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
									if (next)
										void run(async () => {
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
								if (next)
									void run(async () => {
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
