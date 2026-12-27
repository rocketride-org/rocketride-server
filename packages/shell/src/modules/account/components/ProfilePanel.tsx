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
import { ConnectionManager } from '../../../connection/connection';
import { isInVSCode } from '../../../themes/vscode';
import type { ConnectResult, ProfileUpdate } from '../types';
import { workspacesOf } from './OrganizationPanel';
import { WORKSPACES_SECTION_ID } from '../WorkspaceSettings';
import { initials } from './shared';
import { InputField } from '../../../components/input-field/InputField';
import { Button } from '../../../components/button/Button';
import { Card } from '../../../components/card/Card';
import { CardTitle } from '../../../components/settings/SettingsParts';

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
			<div className="rr-set-me">
				<span className="rr-set-me-av" aria-hidden="true">
					{initials(savedName, email)}
				</span>
				<div className="rr-set-me-main">
					<b>{savedName || email}</b>
					<span>{email}</span>
				</div>
			</div>

			{/* Name and email */}
			<Card>
				<form className="rr-set-form" onSubmit={handleSave} noValidate>
					<label className="rr-set-field">
						<span>Name</span>
						<InputField
							invalid={Boolean(error)}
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
						<InputField value={email} readOnly aria-readonly="true" style={who?.emailVerified ? { paddingRight: 90 } : undefined} />
						{who?.emailVerified && (
							<em className="rr-set-note is-tick">
								<Check size={12} />
								Verified
							</em>
						)}
					</label>
					{edited && (
						<div className="rr-set-actions">
							<Button variant="secondary" onClick={() => setName(null)} disabled={saving}>
								Cancel
							</Button>
							<Button type="submit" variant="primary" disabled={saving}>
								Save
							</Button>
						</div>
					)}
				</form>
			</Card>

			{/* The workspace showing */}
			{current && (
				<Card header={<CardTitle>Workspaces</CardTitle>}>
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>{current.name}</b>
							<span>Showing now. {list.length > 1 ? `You belong to ${list.length} workspaces.` : 'Your only workspace.'}</span>
						</div>
						{onNavigateSection && <Button variant="secondary" onClick={() => onNavigateSection(WORKSPACES_SECTION_ID)}>Manage</Button>}
					</div>
				</Card>
			)}

			{/* Sign out */}
			{onLogout && (
				<Card>
					<div className="rr-set-row">
						<div className="rr-set-row-main">
							<b>Sign out</b>
							<span>On this device only.</span>
						</div>
						<Button variant="secondary" onClick={onLogout}>Sign out</Button>
					</div>
				</Card>
			)}
		</div>
	);
};
