// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// API KEYS PANE: Settings > Account > API Keys
// =============================================================================
//
// A lead line, then "Your keys": one row per key with Revoke, which asks in
// place first, and a name field to create one. A new key's secret shows
// once, in its own card, with Copy. Drawn with the Settings classes.
// =============================================================================

import React, { useState } from 'react';
import { Copy, Plus } from 'lucide-react';
import { Ask } from '../../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import type { ApiKeyRecord } from '../types';
import { parseWireDate } from './shared';

/** How long a new key lasts, in days. */
const KEY_DAYS = 90;

/** Props for {@link ApiKeysPane}. */
export interface IApiKeysPaneProps {
	keys: ApiKeyRecord[];
	onCreateKey: (params: { name: string; permissions: string[]; expiresAt?: string }) => Promise<{ key: string }>;
	onRevokeKey: (keyId: string) => Promise<void>;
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

/**
 * Settings > Account > API Keys.
 *
 * @param props - See {@link IApiKeysPaneProps}.
 * @returns The pane.
 */
export const ApiKeysPane: React.FC<IApiKeysPaneProps> = ({ keys, onCreateKey, onRevokeKey }) => {
	injectSettingsStyles();
	const [name, setName] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [fresh, setFresh] = useState<{ name: string; key: string } | null>(null);
	const [copied, setCopied] = useState(false);
	const [asking, setAsking] = useState<string | null>(null);
	const shown = keys.filter((k) => !k.isSession && k.active);

	/** Creates a key from the name field. */
	const create = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		const label = name.trim();
		if (!label) {
			setError('Give the key a name.');
			return;
		}
		setBusy(true);
		setError(null);
		try {
			const body = await onCreateKey({ name: label, permissions: [], expiresAt: new Date(Date.now() + KEY_DAYS * 86400000).toISOString() });
			setFresh({ name: label, key: body.key });
			setCopied(false);
			setName('');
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
					const parts = [k.createdAt ? `created ${day(k.createdAt)}` : '', `last used ${k.lastUsedAt ? day(k.lastUsedAt) : 'never'}`, k.expiresAt ? `expires ${day(k.expiresAt)}` : ''].filter(Boolean);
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
					<button type="submit" className="rr-set-btn is-ink" disabled={busy}>
						<Plus size={14} aria-hidden="true" />
						Create key
					</button>
				</form>
				{error && (
					<p className="rr-set-error" role="alert" style={{ margin: '0 0 14px' }}>
						{error}
					</p>
				)}
			</div>
		</div>
	);
};
