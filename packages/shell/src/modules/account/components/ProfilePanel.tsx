// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ProfilePanel: the signed-in person.
 *
 * A face (initials, name, email), the Name and Email card, the workspace
 * showing with Manage, and Sign out. Drawn with the Settings classes.
 */

import React, { useState } from 'react';
import { Check } from 'lucide-react';
import { SettingsButton, SettingsCard } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import { ConnectionManager } from '../../../connection/connection';
import { isInVSCode } from '../../../themes/vscode';
import type { ConnectResult, ProfileUpdate } from '../types';
import { WORKSPACES_SECTION_ID, workspacesOf } from './OrganizationPanel';
import { initials } from './shared';

// =============================================================================
// PROFILE PANEL
// =============================================================================

/** Props accepted by the ProfilePanel component. */
export interface ProfilePanelProps {
	profile: ConnectResult | null;
	authUser: ConnectResult | null;
	/** Saves the person's details. */
	onSave: (fields: ProfileUpdate) => Promise<void>;
	/** Opens another Settings section (Manage goes to Workspaces). */
	onNavigateSection?: ((sectionId: string) => void) | undefined;
}

/**
 * A face, the Name and Email card, the workspace showing, and Sign out.
 *
 * @param props - See {@link ProfilePanelProps}.
 * @returns The panel.
 */
export const ProfilePanel: React.FC<ProfilePanelProps> = ({ profile, authUser, onSave, onNavigateSection }) => {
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
			<SettingsCard>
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
							<SettingsButton onClick={() => setName(null)} disabled={saving}>
								Cancel
							</SettingsButton>
							<SettingsButton type="submit" variant="primary" disabled={saving}>
								Save
							</SettingsButton>
						</div>
					)}
				</form>
			</SettingsCard>

			{/* The workspace showing */}
			{current && (
				<SettingsCard header="Workspaces">
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>{current.name}</b>
							<span>Showing now. {list.length > 1 ? `You belong to ${list.length} workspaces.` : 'Your only workspace.'}</span>
						</div>
						{onNavigateSection && <SettingsButton onClick={() => onNavigateSection(WORKSPACES_SECTION_ID)}>Manage</SettingsButton>}
					</div>
				</SettingsCard>
			)}

			{/* Sign out */}
			{onLogout && (
				<SettingsCard>
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>Sign out</b>
							<span>On this device only.</span>
						</div>
						<SettingsButton onClick={onLogout}>Sign out</SettingsButton>
					</div>
				</SettingsCard>
			)}
		</div>
	);
};
