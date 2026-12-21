// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ApiKeysPanel: the API keys a person owns.
 *
 * A lead line, then "Your keys": one row per key with Revoke, which asks in
 * place first, and a name field to create one. Scope, beside Create key,
 * unfolds the new key's team, its permissions on that team and the
 * endpoints it may send to; all three are frozen when the key is made. A
 * new key's secret shows once, in its own card, with Copy. Drawn with the
 * Settings classes.
 */

import React, { useState } from 'react';
import { Copy, Plus } from 'lucide-react';
import { Ask } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import type { ApiKeyRecord, TeamRecord } from '../types';
import { DEFAULT_TEAM_PERMS, PermGrid, parseWireDate } from './shared';

// =============================================================================
// PROPS
// =============================================================================

/** Props accepted by the ApiKeysPanel component. */
export interface ApiKeysPanelProps {
	/** The list of API key records to display. */
	keys: ApiKeyRecord[];
	/** Teams a new key may be scoped to. */
	teams: TeamRecord[];
	/**
	 * The owner's HOME team (first of their team order): a new key's
	 * default scope. A key's team is frozen at mint, so reordering the
	 * profile never moves a key; '' when unknown (the key is made for every team).
	 */
	homeTeamId: string;
	/** Creates a key; resolves with the one-time raw key value. */
	onCreateKey: (params: { name: string; permissions: string[]; expiresAt?: string; teamId?: string; endpoints?: string[] }) => Promise<{ key: string }>;
	/** Revokes a key by id. */
	onRevokeKey: (keyId: string) => Promise<void>;
}

// =============================================================================
// HELPERS
// =============================================================================

/** How long a new key lasts, in days. */
const KEY_DAYS = 90;

/**
 * A key's team for its row: '' for a key on every team. A set but
 * unresolved teamId must NOT read as every team.
 *
 * @param k - The API key record.
 * @returns The team's name, or ''.
 */
function teamScope(k: ApiKeyRecord): string {
	return k.teamId == null ? '' : (k.teamName ?? 'Unknown team');
}

/**
 * A key's endpoints for its row: '' for an UNSCOPED key (null or absent);
 * "no endpoints" for a scoped key whose list is empty (the server's check
 * admits no address then).
 *
 * @param k - The key record.
 * @returns The words.
 */
function endpointScope(k: ApiKeyRecord): string {
	if (k.endpoints == null) return '';
	return k.endpoints.length > 0 ? `endpoints ${k.endpoints.join(', ')}` : 'no endpoints';
}

/**
 * One endpoint pattern: an exact address `developerId.pipelineId.source`, or
 * `developerId.pipelineId.*` for any source of that pipe. Nothing broader;
 * the server enforces the same grammar.
 */
const ENDPOINT_PATTERN = /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.(?:[A-Za-z0-9_-]+|\*)$/;

/**
 * Parses the endpoints text: patterns separated by whitespace or commas.
 * Empty text = an unscoped key.
 *
 * @param text - The endpoints input.
 * @returns The accepted patterns and the entries that failed the grammar.
 */
export function parseEndpointScope(text: string): { endpoints: string[]; invalid: string[] } {
	const entries = text
		.split(/[\s,]+/)
		.map((s) => s.trim())
		.filter(Boolean);
	return {
		endpoints: entries.filter((e) => ENDPOINT_PATTERN.test(e)),
		invalid: entries.filter((e) => !ENDPOINT_PATTERN.test(e)),
	};
}

/**
 * A wire date as "3 Dec 2026".
 *
 * @param iso - The wire date.
 * @returns The day.
 */
function day(iso: string): string {
	return parseWireDate(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

/**
 * Copies text, with the older select-and-copy where the clipboard API is missing.
 *
 * @param text - The text.
 * @returns True when it was copied.
 */
async function copyText(text: string): Promise<boolean> {
	try {
		if (navigator.clipboard?.writeText) {
			await navigator.clipboard.writeText(text);
			return true;
		}
	} catch {
		// fall through to the older way
	}
	const area = document.createElement('textarea');
	area.value = text;
	area.setAttribute('readonly', '');
	area.style.position = 'fixed';
	area.style.opacity = '0';
	document.body.appendChild(area);
	area.select();
	let ok = false;
	try {
		ok = document.execCommand('copy');
	} catch {
		ok = false;
	}
	area.remove();
	return ok;
}

// =============================================================================
// API KEYS PANEL
// =============================================================================

/**
 * The API keys: the list, Create key with its Scope, and the new secret.
 *
 * @param props - See {@link ApiKeysPanelProps}.
 * @returns The panel.
 */
export const ApiKeysPanel: React.FC<ApiKeysPanelProps> = ({ keys, teams, homeTeamId, onCreateKey, onRevokeKey }) => {
	injectSettingsStyles();
	const [name, setName] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [fresh, setFresh] = useState<{ name: string; key: string } | null>(null);
	const [copied, setCopied] = useState(false);
	const [asking, setAsking] = useState<string | null>(null);
	const shown = keys.filter((k) => !k.isSession && k.active);

	// The scope: the owner's home team with its member permissions until someone picks ('' = every team)
	const [scoping, setScoping] = useState(false);
	const [pickedTeam, setPickedTeam] = useState<string | null>(null);
	const [pickedPerms, setPickedPerms] = useState<string[] | null>(null);
	const [endpoints, setEndpoints] = useState('');
	const teamId = pickedTeam ?? (teams.some((t) => t.id === homeTeamId) ? homeTeamId : '');
	const perms = pickedPerms ?? (teamId ? DEFAULT_TEAM_PERMS : []);

	/** Creates a key from the name field and the scope. */
	const create = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		const label = name.trim();
		if (!label) {
			setError('Give the key a name.');
			return;
		}
		if (teamId && perms.length === 0) {
			setError('A key on one team needs at least one permission.');
			return;
		}
		// The server refuses anything broader than one pipeline, so refuse it here first
		const scope = parseEndpointScope(endpoints);
		if (scope.invalid.length > 0) {
			setError(`Not an endpoint address: ${scope.invalid.join(', ')}`);
			return;
		}
		setBusy(true);
		setError(null);
		try {
			const body = await onCreateKey({
				name: label,
				permissions: teamId ? perms : [],
				expiresAt: new Date(Date.now() + KEY_DAYS * 86400000).toISOString(),
				...(teamId ? { teamId } : {}),
				...(scope.endpoints.length > 0 ? { endpoints: scope.endpoints } : {}),
			});
			setFresh({ name: label, key: body.key });
			setCopied(false);
			setName('');
			setScoping(false);
			setPickedTeam(null);
			setPickedPerms(null);
			setEndpoints('');
		} catch (err) {
			setError(err instanceof Error ? err.message : 'That key could not be made. Try again.');
		} finally {
			setBusy(false);
		}
	};

	/** Revokes a key after the question. */
	const revoke = async (id: string): Promise<void> => {
		setBusy(true);
		setError(null);
		try {
			await onRevokeKey(id);
			setAsking(null);
		} catch (err) {
			setError(err instanceof Error ? err.message : 'That key could not be revoked. Try again.');
		} finally {
			setBusy(false);
		}
	};

	const teamName = teams.find((t) => t.id === teamId)?.name ?? '';
	return (
		<div className="rr-set-stack">
			<p className="rr-set-lead">Keys let your own code call your endpoints and MCP servers. A key acts as you, so keep it out of shared code.</p>

			{fresh && (
				<div className="rr-set-card">
					<p className="rr-set-p">
						<b>{fresh.name}</b> is ready. Copy it now: it will not be shown again.
					</p>
					<div className="rr-set-secret">
						<code>{fresh.key}</code>
						<button type="button" className="rr-set-btn" onClick={() => void copyText(fresh.key).then(setCopied)}>
							<Copy size={14} aria-hidden="true" />
							{copied ? 'Copied' : 'Copy'}
						</button>
					</div>
				</div>
			)}

			<div className="rr-set-card">
				<h4>Your keys</h4>
				{shown.length === 0 && <p className="rr-set-empty">No keys yet.</p>}
				{shown.map((k) => {
					const parts = [teamScope(k), endpointScope(k), k.createdAt ? `created ${day(k.createdAt)}` : '', `last used ${k.lastUsedAt ? day(k.lastUsedAt) : 'never'}`, k.expiresAt ? `expires ${day(k.expiresAt)}` : ''].filter(Boolean);
					return (
						<React.Fragment key={k.id}>
							<div className="rr-set-row">
								<div className="rr-set-row-main">
									<b>{k.name}</b>
									<span>{parts.join(' · ')}</span>
								</div>
								<button type="button" className="rr-set-btn is-quiet" aria-expanded={asking === k.id} disabled={asking === k.id} onClick={() => setAsking(k.id)}>
									Revoke
								</button>
							</div>
							{asking === k.id && (
								<Ask yes="Revoke" busy={busy} onYes={() => void revoke(k.id)} onNo={() => setAsking(null)}>
									Revoke <b>{k.name}</b>? Apps using this key stop working.
								</Ask>
							)}
						</React.Fragment>
					);
				})}
				<form className="rr-set-inline" onSubmit={(e) => void create(e)} noValidate>
					<input
						className={`rr-set-input${error ? ' is-error' : ''}`}
						value={name}
						onChange={(e) => {
							setName(e.target.value);
							setError(null);
						}}
						placeholder="Key name, such as Laptop scripts"
						aria-label="Key name"
						maxLength={80}
					/>
					<button type="button" className="rr-set-btn is-quiet" aria-expanded={scoping} aria-controls="rr-key-scope" onClick={() => setScoping(!scoping)}>
						Scope
					</button>
					<button type="submit" className="rr-set-btn is-ink" disabled={busy}>
						<Plus size={14} aria-hidden="true" />
						Create key
					</button>
				</form>
				{scoping && (
					<div id="rr-key-scope" className="rr-set-form" role="group" aria-label="The new key's scope">
						<div className="rr-set-field" role="radiogroup" aria-label="Team">
							<span>Team</span>
							<p className="rr-set-note">{teamId ? `The key works through ${teamName} only${teamId === homeTeamId ? ', your home team' : ''}. Reordering your teams never moves it.` : 'The key works through every team you are on, in your team order at each call.'}</p>
							<div className="rr-set-pick">
								{[{ id: '', name: 'Every team' }, ...teams].map((t) => (
									<label key={t.id}>
										<input
											type="radio"
											name="rr-key-team"
											checked={teamId === t.id}
											onChange={() => {
												// Permissions are team-relative; reset on scope change
												setPickedTeam(t.id);
												setPickedPerms([]);
												setError(null);
											}}
										/>
										<span>{t.name}</span>
									</label>
								))}
							</div>
						</div>
						{teamId && (
							<div className="rr-set-field" role="group" aria-label="Permissions">
								<span>Permissions</span>
								<PermGrid
									value={perms}
									onChange={(next) => {
										setPickedPerms(next);
										setError(null);
									}}
								/>
							</div>
						)}
						<div className="rr-set-field">
							<span>Endpoints</span>
							<p className="rr-set-note">An exact developerId.pipelineId.source, or developerId.pipelineId.* for every source of one pipeline. Separate several with spaces or commas.</p>
							<input
								className="rr-set-input"
								value={endpoints}
								onChange={(e) => {
									setEndpoints(e.target.value);
									setError(null);
								}}
								placeholder="Every endpoint"
								aria-label="Endpoints"
								spellCheck={false}
							/>
						</div>
					</div>
				)}
				{error && (
					<p className="rr-set-error" role="alert" style={{ margin: '0 0 14px' }}>
						{error}
					</p>
				)}
			</div>
		</div>
	);
};
