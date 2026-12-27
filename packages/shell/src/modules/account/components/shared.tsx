// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Account module shared sub-components, constants, and helper functions.
 *
 * These small presentational primitives (Badge, Avatar, PermGrid,
 * PersonRow) are used across the account panels. Keeping them in a single
 * file avoids circular imports and makes it easy to find every reusable piece.
 *
 * All styles delegate to commonStyles where possible; only account-specific
 * layout tokens that have no common equivalent are defined locally.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { showToast } from '../../../components/toast/Toast';
import { commonStyles } from '../../../themes/styles';
import { ToggleGroup } from '../../../components/toggle-group/ToggleGroup';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Derives up to two initials from a display name, falling back to the first
 * character of the email address, and finally "U" if both are empty.
 *
 * @param name  - The user's display name (may be empty or whitespace).
 * @param email - The user's email address used as a fallback seed.
 * @returns A 1-2 character uppercase initials string.
 */
export function initials(name: string, email: string): string {
	if (name?.trim())
		return name
			.split(' ')
			.filter(Boolean)
			.slice(0, 2)
			.map((p) => p[0].toUpperCase())
			.join('');
	if (email?.trim()) return email[0].toUpperCase();
	return 'U';
}

/**
 * Deterministically maps a seed string to one of seven brand-aligned colors
 * using a simple polynomial hash, so the same name always yields the same color.
 *
 * @param seed - Any non-empty string (typically a display name or email).
 * @returns A CSS hex color string.
 */
export function avatarColor(seed: string): string {
	const colors = ['#4a6fa5', '#6b7b8d', '#5b7a6e', '#7c6d82', '#5c798f', '#6e7f6b', '#8a7968'];
	// Polynomial rolling hash — keeps the result in unsigned 32-bit range via >>> 0.
	let h = 0;
	for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) >>> 0;
	return colors[h % colors.length];
}

/**
 * Parses a wire datetime string per the platform contract: server datetimes
 * are UTC, but the wire carries them ZONE-LESS ('2026-07-16T19:40:45') and
 * JavaScript parses a zone-less datetime as LOCAL — silently skewing every
 * timestamp by the viewer's zone offset. Zone-less strings are stamped 'Z'
 * before parsing; strings that already carry a zone pass through.
 *
 * @param iso - An ISO 8601 wire string.
 * @returns The parsed Date (UTC instant).
 */
export function parseWireDate(iso: string): Date {
	const trimmed = iso.trim();
	// Already zoned (Z or ±hh:mm offset)? Parse verbatim.
	if (/(?:Z|[+-]\d{2}:?\d{2})$/i.test(trimmed)) return new Date(trimmed);
	// Zone-less datetime: normalize the separator and stamp UTC.
	if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(trimmed)) return new Date(`${trimmed.replace(' ', 'T')}Z`);
	return new Date(trimmed);
}

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * Human-friendly display labels for permission keys.
 * Used by PermPill and anywhere else a permission needs a readable name.
 */
export const PERM_DISPLAY: Record<string, string> = {
	'org.admin': 'Org: Admin',
	'team.admin': 'Team: Admin',
	'task.control': 'Task: Control',
	'task.monitor': 'Task: Monitor',
	'task.debug': 'Task: Debug',
	'task.data': 'Task: Data',
	'task.store': 'Task: Storage',
	'app.publish': 'App: Publish',
	'pipeline.publish': 'Pipeline: Publish',
	'node.publish': 'Node: Publish',
};

/**
 * Static list of known permission keys with human-readable descriptions.
 * Drives both PermGrid and the add-member / edit-perms modals.
 */
export const PERMS = [
	{ key: 'task.control', desc: 'Start / stop tasks' },
	{ key: 'task.data', desc: 'Submit data to tasks' },
	{ key: 'task.monitor', desc: 'View status & events' },
	{ key: 'task.store', desc: 'Access file storage' },
	{ key: 'app.publish', desc: 'Publish apps' },
	{ key: 'pipeline.publish', desc: 'Publish pipelines' },
	{ key: 'node.publish', desc: 'Publish nodes' },
	{ key: 'team.admin', desc: 'Manage team members' },
];

/** The permissions a person or key gets on a team unless someone picks others. */
export const DEFAULT_TEAM_PERMS = ['task.control', 'task.monitor'];

// =============================================================================
// BADGE
// =============================================================================

/** Per-variant color overrides applied on top of commonStyles.badge. */
const badgeVariants: Record<string, CSSProperties> = {
	active: { background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-color-success)' },
	admin: { background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-brand)' },
	member: { background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-text-secondary)' },
	pending: { background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-color-warning)' },
	expired: { background: 'var(--rr-bg-surface-alt)', color: 'var(--rr-color-error)' },
};

/**
 * A small inline pill badge that delegates to commonStyles.badge for shape
 * and applies per-variant color overrides.
 *
 * @param variant  - Determines the background and text color.
 * @param children - Badge label content.
 */
export const Badge: React.FC<{ variant: 'active' | 'admin' | 'member' | 'pending' | 'expired'; children: React.ReactNode }> = ({ variant, children }) => (
	<span style={{ ...commonStyles.badge, ...badgeVariants[variant] }}>
		{/* Active variant gets a green dot indicator to the left of its label. */}
		{variant === 'active' && <span style={commonStyles.indicatorSuccess} />}
		{children}
	</span>
);

// =============================================================================
// AVATAR
// =============================================================================

/**
 * A circular (or square-rounded) avatar that renders generated initials on a
 * deterministic color background. No image loading required.
 *
 * @param name   - Display name used for initials and color seed.
 * @param email  - Fallback seed when name is empty.
 * @param size   - Diameter in pixels; defaults to 28.
 * @param square - When true, renders with rounded-square corners instead of a circle.
 */
export const Avatar: React.FC<{ name: string; email?: string; size?: number; square?: boolean }> = ({ name, email = '', size = 28, square }) => (
	<div
		style={{
			...commonStyles.iconBox,
			width: size,
			height: size,
			borderRadius: square ? 7 : '50%',
			background: avatarColor(name || email),
			fontSize: size * 0.38,
			fontWeight: 700,
			color: 'var(--rr-fg-button)',
		}}
	>
		{initials(name, email)}
	</div>
);

// =============================================================================
// PERM CHECKBOX GRID
// =============================================================================

/**
 * The permissions as the shell's multi-select ToggleGroup, one per known
 * permission, each with the permission's display name as its tooltip.
 *
 * @param value    - The currently selected permission keys.
 * @param onChange - Called with the updated array after each toggle.
 * @param autoFocus - Focus the grid when it opens.
 */
export const PermGrid: React.FC<{ value: string[]; onChange: (v: string[]) => void; autoFocus?: boolean }> = ({ value, onChange, autoFocus }) => (
	<ToggleGroup
		multi
		wrap
		autoFocus={autoFocus}
		aria-label="Permissions"
		options={PERMS.map(({ key, desc }) => ({ id: key, label: desc, title: PERM_DISPLAY[key] ?? key }))}
		values={value}
		onToggle={(key) => onChange(value.includes(key) ? value.filter((p) => p !== key) : [...value, key])}
	/>
);

// =============================================================================
// PERSON ROW
// =============================================================================

/** One person: initials, name with "(you)" and a role pill, the email under it, then what is on the right. */
export const PersonRow: React.FC<{ name: string; email?: string; you?: boolean; role?: string; invited?: boolean; children?: React.ReactNode }> = ({ name, email, you, role, invited, children }) => (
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

// =============================================================================
// ATTEMPT
// =============================================================================

/** What a failed change says when the server gave no reason. */
export const CHANGE_FAILED = 'That could not be changed. Try again.';

/**
 * Runs a change and says how it went.
 *
 * @param action - The change.
 * @param done - The toast after it.
 * @returns True when it went.
 */
export async function attempt(action: () => Promise<unknown>, done: string): Promise<boolean> {
	try {
		await action();
		if (done) showToast(done);
		return true;
	} catch (err) {
		showToast(err instanceof Error && err.message ? err.message : CHANGE_FAILED);
		return false;
	}
}
