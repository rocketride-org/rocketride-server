// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// NEW CONNECTION MODAL — add or edit a saved connection, two paths
// =============================================================================
//
// "From pipeline": the shared pipe picker (plan 3.6): the pipelines
// published to the caller and their teams, a store search, or a typed
// address, then the picked pipe's `database` nodes from `interfaces()`.
// Never the running tasks. The choice binds the saved connection, so the
// picker writes nothing into the URL here.
//
// "Direct": pick a database node type from the services catalog, then
// configure it with the shared NodeConfigForm — the pipeline editor's own
// config form (schema-driven). The full Pipe schema is fetched on demand
// (the cached services summary may not carry it); the form mounts once it
// resolves. The node holds no login: the record names a keyring connection
// of the node's credential type, one of the person's own picked here or a
// new one created from the host, port, user and password typed here (scope
// user, allowing the write tier and the record's database). Only a
// connection that allows the write tier can be picked: this editor never
// grants it. A picked connection that does not allow the database is
// allowed it first. Save
// validates the single component server-side before persisting, and the
// record stores no secret.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConnectionManager, ContentHeader, InputField, Modal, NodeConfigForm, PIPELINE_SCHEMA_VERSION, PropertyField, ToggleGroup, hasConfigurableSchema, validationProblemFromResponse } from 'shell';
import type { IFormData, INodeConfigFormHandle, IService } from 'shell';
import type { CredentialRecord } from 'rocketride';
import { PipePicker } from 'shared/components/pipe-picker';
import type { IPipeChoice } from 'shared/components/pipe-picker';
import {
	DATABASE_CLASS_TYPE,
	allowsWrite, choiceAfterListing, commitThenFinish, connectionForSave, createRecordConnection, credentialTypeOfService, endpointFromChoice, holdsPassword, loginDraftOf, loginFromDraft,
	newConnectionId, readConfigField, runOneSave, sessionRecordId, upsertSavedConnection, withoutLogin,
} from '../connect';
import { useSqlEnv } from '../sqlEnv';
import type { CreatedForRetry, LoginDraft, SqlEndpoint, SavedSqlConnection } from '../connect';
import { DatabaseIcon } from '../icons';

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * The catalog nodes a direct connection may configure: every service carrying
 * the `database` classType — the catalog is the word for what a node is, never
 * a list kept here (plan 3.6).
 *
 * @param services - The services summary map (name -> entry).
 * @returns The provider names, sorted.
 */
function databaseProviders(services: Record<string, unknown>): string[] {
	return Object.entries(services)
		.filter(([, entry]) => {
			const classType = (entry as { classType?: unknown } | undefined)?.classType;
			return Array.isArray(classType) && classType.includes(DATABASE_CLASS_TYPE);
		})
		.map(([name]) => name)
		.sort();
}

/** Fallback titles when the services summary has not arrived yet. */
const PROVIDER_TITLES: Record<string, string> = {
	db_mysql: 'MySQL',
	db_postgres: 'PostgreSQL',
	db_clickhouse: 'ClickHouse',
};

/** The connection choice that creates a new connection instead of picking one. */
const NEW_CONNECTION = '*new*';

/** The TLS modes of the database credential types, as libpq names them. */
const TLS_OPTIONS = [
	{ id: 'disable', label: 'Disable' },
	{ id: 'allow', label: 'Allow' },
	{ id: 'prefer', label: 'Prefer' },
	{ id: 'require', label: 'Require' },
	{ id: 'verify-ca', label: 'Verify CA' },
	{ id: 'verify-full', label: 'Verify full' },
];

/** The TLS mode a new connection takes when none is chosen (the credential types' default). */
const DEFAULT_TLS = 'prefer';

/**
 * The database a direct record's node opens: the form's value, else the
 * schema's default for the field (the form may leave a default unstated).
 *
 * @param formData - The node config the form submitted.
 * @param service - The node's full service definition.
 * @returns The database name, or '' when neither names one.
 */
function databaseOf(formData: IFormData, service: IService | null): string {
	// Step 1: what the form holds
	const typed = readConfigField(formData, 'database');
	if (typeof typed === 'string' && typed.trim()) return typed.trim();

	// Step 2: the field's default in the node's schema
	const fields = service?.properties as unknown as Array<{ path?: unknown; default?: unknown } | null> | undefined;
	const field = fields?.find((p) => p?.path === 'database');
	return typeof field?.default === 'string' ? field.default.trim() : '';
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Path switch row (From pipeline / Direct). */
	pathRow: {
		display: 'flex',
		gap: 6,
		marginBottom: 14,
	} as CSSProperties,

	/** One path switch chip. */
	pathChip: (active: boolean): CSSProperties => ({
		padding: '5px 12px',
		borderRadius: 5,
		fontSize: 12.5,
		fontWeight: 600,
		cursor: 'pointer',
		border: `1px solid ${active ? 'var(--rr-brand)' : 'var(--rr-border)'}`,
		background: active ? 'var(--rr-bg-list-active)' : 'var(--rr-bg-input)',
		color: active ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
	}),

	/** Labelled field block. */
	field: {
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
		marginBottom: 12,
	} as CSSProperties,

	fieldLabel: {
		fontSize: 11,
		fontWeight: 600,
		textTransform: 'uppercase',
		letterSpacing: '0.5px',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	input: {
		padding: '6px 10px',
		border: '1px solid var(--rr-border)',
		background: 'var(--rr-bg-input)',
		color: 'var(--rr-text-primary)',
		borderRadius: 4,
		fontSize: 13,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	/** Scrolling selection list (endpoints / providers). */
	list: {
		maxHeight: 260,
		overflowY: 'auto',
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
	} as CSSProperties,

	/** One selectable row. */
	row: (selected: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		padding: '7px 10px',
		cursor: 'pointer',
		fontSize: 13,
		background: selected ? 'var(--rr-bg-list-active)' : 'transparent',
		color: selected ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
	}),

	rowDetail: {
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
		marginLeft: 'auto',
		paddingLeft: 12,
	} as CSSProperties,

	/** Fixed glyph slot — the app icons fill whatever box they are given. */
	rowGlyph: {
		display: 'inline-flex',
		width: 16,
		height: 16,
		flexShrink: 0,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The pipeline path's current binding, above the picker. */
	chosenLine: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
		marginBottom: 8,
	} as CSSProperties,

	/** Muted state line inside the list box. */
	listEmpty: {
		padding: 14,
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Scroll region around the config form (direct path, modal chrome). */
	formScroll: {
		maxHeight: '48vh',
		overflowY: 'auto',
		paddingRight: 4,
	} as CSSProperties,

	bannerWrap: {
		marginBottom: 12,
	} as CSSProperties,

	// ── Page chrome (the top-level-tab flow) ─────────────────────────────────

	/** Document root: header + scrolling body column. */
	pageRoot: {
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minHeight: 0,
		minWidth: 0,
	} as CSSProperties,

	/** The page's single scroll region (the form scrolls with it). */
	pageScroll: {
		flex: 1,
		minHeight: 0,
		overflowY: 'auto',
		padding: '16px 24px 24px',
	} as CSSProperties,

	/** Form column, modal-width so the fields don't stretch across the tab. */
	pageBody: {
		maxWidth: 560,
	} as CSSProperties,

	// ── Direct path: the keyring connection ──────────────────────────────────

	/** A muted sentence under a field label. */
	fieldHint: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The new connection's fields, indented under the choice. */
	loginFields: {
		display: 'flex',
		flexDirection: 'column',
		marginTop: 10,
		paddingLeft: 12,
		borderLeft: '2px solid var(--rr-border)',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link NewConnectionModal}. */
export interface NewConnectionModalProps {
	/** The connection being edited, or null to create a new one. */
	editing: SavedSqlConnection | null;
	/** Close the editor (saved or cancelled). */
	onClose: () => void;
	/** Called with the saved record (id included) after a save. */
	onSaved?: (saved: SavedSqlConnection) => void;
	/**
	 * Commits the record to the saved-connection list, settling with the
	 * write: the editor reports a save and closes only once it is through,
	 * and a rejection keeps it open with the error. Defaults to the local
	 * store (owner realms). Isolated editor documents pass the controller's
	 * `sql.saveConnection` op, so the commit executes in the OWNER realm
	 * (see savedConnections.ts ownership) and its reply carries the write's
	 * outcome back.
	 */
	commit?: (conn: SavedSqlConnection) => Promise<void>;
	/** Render as a full document page (ContentHeader + body) instead of a
	 *  modal — the top-level-tab flow. */
	page?: boolean;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The add/edit connection modal: the pipe-picker path and the direct
 * node-config path behind one path switch.
 *
 * @param props - {@link NewConnectionModalProps}.
 */
const NewConnectionModal: React.FC<NewConnectionModalProps> = ({ editing, onClose, onSaved, commit = upsertSavedConnection, page = false }) => {
	const env = useSqlEnv();

	// ── Shared state ─────────────────────────────────────────────────────────
	const [path, setPath] = useState<'pipeline' | 'direct'>(editing?.mode ?? 'pipeline');
	const [name, setName] = useState(editing?.name ?? '');
	const [error, setError] = useState('');
	const [saving, setSaving] = useState(false);

	// ── Pipeline path: the pipe picker's choice ──────────────────────────────
	// The node chosen in the picker; an edited connection keeps its saved
	// binding until another node is chosen.
	const [chosen, setChosen] = useState<SqlEndpoint | null>(null);
	const savedBinding = editing?.mode === 'pipeline' ? { address: editing.address, nodeId: editing.nodeId } : null;
	const handleChoose = useCallback((choice: IPipeChoice) => {
		setError('');
		setChosen(endpointFromChoice(choice));
	}, []);

	// ── Direct path: provider pick + schema fetch ────────────────────────────
	const [provider, setProvider] = useState<string | null>(editing?.mode === 'direct' ? editing.provider : null);
	const [service, setService] = useState<IService | null>(null);
	const [schemaError, setSchemaError] = useState('');
	// The form never holds a login field: an old record's stay out of it, and
	// the save writes the config without them.
	const [config, setConfig] = useState<IFormData>(editing?.mode === 'direct' ? withoutLogin(editing.config) : {});
	const [envKeys, setEnvKeys] = useState<string[]>([]);
	const formRef = useRef<INodeConfigFormHandle | null>(null);
	// Whether a pipeline save is waiting on its write (runOneSave)
	const saveInFlight = useRef(false);
	// A new record's id for this editor session (sessionRecordId): a retried save updates, never duplicates
	const newRecordId = useRef<string | null>(null);
	// The last connection a save of this session created, with what it was made from: reused by an unchanged retry after a failed write (connectionForSave)
	const createdForRetry = useRef<CreatedForRetry | null>(null);

	// ── Direct path: the keyring connection the node logs in with ────────────
	// The node's credential type comes from its service definition; the
	// person's own connections of that type are the ones a record may name.
	const credentialType = useMemo(() => credentialTypeOfService(service), [service]);
	const [ownConnections, setOwnConnections] = useState<CredentialRecord[] | null>(null);
	const [listError, setListError] = useState('');
	const [choice, setChoice] = useState<string>(editing?.mode === 'direct' && editing.connectionId ? editing.connectionId : NEW_CONNECTION);
	// Why the connection the edited record named cannot be kept: it is no
	// longer listed, or it does not allow the write tier the node asks for.
	const [namedUnusable, setNamedUnusable] = useState<'missing' | 'read-only' | null>(null);
	// Only connections allowing `write` can be named; the others are listed
	// by name in a note, never granted it here.
	const writable = useMemo(() => ownConnections?.filter(allowsWrite) ?? null, [ownConnections]);
	const readOnly = useMemo(() => ownConnections?.filter((row) => !allowsWrite(row)) ?? [], [ownConnections]);
	// A record that still holds its old login starts the new connection from
	// it, so saving moves the password out of the workspace settings.
	const [login, setLogin] = useState<LoginDraft>(() => loginDraftOf(editing));
	const editingHoldsPassword = editing !== null && holdsPassword(editing);

	// Provider titles from the cached services summary (fallback map until it
	// arrives — the summary fetch is lazy and connection-scoped).
	const providerTitle = useCallback((p: string): string => {
		const { services } = ConnectionManager.getInstance().getCachedServices();
		const entry = services[p] as { title?: string } | undefined;
		return entry?.title ?? PROVIDER_TITLES[p] ?? p;
	}, []);

	// The full Pipe schema is fetched on demand once a provider is picked.
	useEffect(() => {
		if (!provider || !env.ready) { setService(null); return; }
		let alive = true;
		setService(null);
		setSchemaError('');
		void (async () => {
			try {
				const def = (await env.getService(provider)) as IService | undefined;
				if (!alive) return;
				if (!def?.properties || !hasConfigurableSchema(def)) {
					setSchemaError(`No configuration schema for ${providerTitle(provider)}.`);
					return;
				}
				setService(def);
			} catch (err) {
				if (alive) setSchemaError(err instanceof Error ? err.message : String(err));
			}
		})();
		return () => { alive = false; };
	}, [provider, env, providerTitle]);

	// Env-var names feed the form's `${}` autocomplete (server-encrypted values).
	useEffect(() => {
		if (!env.ready) { setEnvKeys([]); return; }
		void env.getEnvironmentKeys().then((keys) => setEnvKeys(keys));
	}, [env]);

	// The person's own connections of the node's credential type, read once
	// the type is known. A failure still lets a new connection be created.
	useEffect(() => {
		if (!credentialType || !env.ready) { setOwnConnections(null); return; }
		let alive = true;
		setOwnConnections(null);
		setListError('');
		void (async () => {
			let rows: CredentialRecord[] = [];
			let listFailed = false;
			try {
				rows = await env.keyring().list(credentialType);
			} catch (err) {
				listFailed = true;
				if (alive) setListError(err instanceof Error ? err.message : String(err));
			}
			if (!alive) return;
			setOwnConnections(rows);
			// A listing that failed says nothing about the named connection: the
			// choice stays on it, with no "missing" warning, and no new one is
			// made in its place unless the person picks "New connection"
			const listing = listFailed ? null : rows;
			// A named connection no longer listed was deleted, and one that
			// does not allow write cannot serve the node: say which, and fall
			// back to creating one
			setChoice((current) => {
				const next = choiceAfterListing(current, listing, NEW_CONNECTION);
				if (next.unusable) setNamedUnusable(next.unusable);
				return next.choice;
			});
		})();
		return () => { alive = false; };
	}, [credentialType, env]);

	// ── Save paths ───────────────────────────────────────────────────────────

	/**
	 * Persists the pipeline-bound record from the chosen node. One save at a
	 * time: Save is disabled while the write is pending, so a second click
	 * cannot save a second record, and a refused write lets Save run again.
	 */
	const savePipeline = useCallback(() => runOneSave(saveInFlight, setSaving, async () => {
		if (!chosen) {
			// Nothing new chosen: an edited connection keeps its binding and
			// takes the new name.
			if (editing?.mode === 'pipeline') {
				const kept: SavedSqlConnection = { ...editing, name: name.trim() || editing.name };
				await commitThenFinish(commit, kept, { onSaved, onClose, onError: setError });
				return;
			}
			setError('Choose a database node.');
			return;
		}
		const record: SavedSqlConnection = {
			id: sessionRecordId(newRecordId, editing?.id, newConnectionId),
			mode: 'pipeline' as const,
			name: name.trim() || chosen.nodeName,
			address: chosen.address,
			pipelineName: chosen.pipelineName,
			nodeId: chosen.nodeId,
		};
		await commitThenFinish(commit, record, { onSaved, onClose, onError: setError });
	}), [chosen, name, editing, commit, onClose, onSaved]);

	/**
	 * Validates the configured component server-side, settles the keyring
	 * connection the record names (creating it, or allowing it the record's
	 * database), then persists the record with no login field in it.
	 *
	 * @param formData - The node config the form submitted.
	 */
	const saveDirect = useCallback(async (formData: IFormData) => {
		if (!provider) return;
		setSaving(true);
		setError('');
		try {
			// Step 1: the node config must validate as a component
			if (env.ready) {
				// Single-component validate payload (the editor's shape). The
				// `ui` block is canvas bookkeeping the validator ignores, but
				// IProjectComponent requires it structurally.
				const payload = {
					version: PIPELINE_SCHEMA_VERSION,
					component: {
						id: `${provider}_1`,
						provider,
						config: formData,
						ui: { position: { x: 0, y: 0 }, measured: { width: 0, height: 0 }, nodeType: 'service' },
					},
				};
				const resp = await env.validate(payload as unknown as Record<string, unknown>);
				const problem = validationProblemFromResponse(resp);
				if (problem) throw new Error(problem);
			}

			// Step 2: what the connection must allow, and its type
			const recordId = sessionRecordId(newRecordId, editing?.id, newConnectionId);
			const recordName = name.trim() || providerTitle(provider);
			const database = databaseOf(formData, service);
			if (!database) throw new Error('Name the database this connection opens.');
			if (!credentialType) throw new Error(`${providerTitle(provider)} declares no connection type, so it cannot log in.`);
			const keyring = env.keyring();

			// Step 3: the connection the record names: a new one made from the
			// fields typed here, or a picked one, allowed the database when it
			// does not allow it yet
			let connectionId: string;
			if (choice === NEW_CONNECTION) {
				// A retry of a save whose write failed reuses the connection that
				// save created, when the login is unchanged (connectionForSave)
				const recordLogin = loginFromDraft(login, credentialType, database);
				connectionId = await connectionForSave(
					createdForRetry,
					JSON.stringify([credentialType, recordLogin]),
					() => createRecordConnection(keyring, credentialType, recordName, recordId, recordLogin),
					() => keyring.list(credentialType),
				);
			} else {
				const picked = writable?.find((row) => row.id === choice);
				// A listing that failed cannot confirm the connection chosen: say so, rather than send the person to choose another
				if (!picked && listError) throw new Error(`Could not read your connections, so the one chosen cannot be checked: ${listError}. Try again, or create a new one.`);
				if (!picked) throw new Error('Choose a connection that allows write, or create a new one.');
				if (!picked.scopes.includes(database)) await keyring.allow(picked.id, [...picked.scopes, database]);
				connectionId = picked.id;
			}

			// Step 4: the record names the connection and holds no login field
			const record: SavedSqlConnection = {
				id: recordId,
				mode: 'direct' as const,
				name: recordName,
				provider,
				config: withoutLogin(formData),
				connectionId,
			};
			// Reported saved, and closed, only once the write is through; a
			// rejected write keeps the editor open and the connection in place
			await commitThenFinish(commit, record, { onSaved, onClose, onError: setError }, login.password || undefined);
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err));
		} finally {
			setSaving(false);
		}
	}, [provider, env, name, editing, commit, onClose, onSaved, providerTitle, service, credentialType, choice, login, writable, listError]);

	/** Footer Save — routes to the active path. */
	const handleSave = useCallback(() => {
		setError('');
		if (path === 'pipeline') void savePipeline();
		// Direct: drive the form submit; saveDirect runs on validation pass.
		else formRef.current?.submit();
	}, [path, savePipeline]);

	/**
	 * Picks the direct path's database type: a fresh node config, and a fresh
	 * connection choice, since connections are of one credential type.
	 *
	 * @param p - The provider picked.
	 */
	const pickProvider = useCallback((p: string) => {
		setProvider(p);
		setConfig({});
		setChoice(NEW_CONNECTION);
		setNamedUnusable(null);
	}, []);

	// No list-readiness gate here: commits run in (or are queued for) the
	// OWNER realm's loaded store, so a save can never land on a half-loaded
	// list whatever this document's own read state is. The direct path waits
	// for the person's connections, which the choice is made from.
	const saveReady = path === 'pipeline' ? chosen !== null || savedBinding !== null : provider !== null && service !== null && ownConnections !== null;

	// Database providers, stable order. Direct connections configure a node of their own: every catalog node
	// carrying the `database` classType is offered — the catalog is the word
	// for what a node is, never a list kept here (plan 3.6).
	// Read now and again whenever the catalog is (re)delivered: the modal can
	// mount before the first services response, when the cache is empty.
	const [dbProviders, setDbProviders] = useState<string[]>(() => databaseProviders(ConnectionManager.getInstance().getCachedServices().services));
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		setDbProviders(databaseProviders(cm.getCachedServices().services));
		return cm.on('shell:servicesUpdated', ({ services }) => setDbProviders(databaseProviders(services)));
	}, []);

	// ── Render ───────────────────────────────────────────────────────────────

	const title = editing ? 'Edit Connection' : 'New Connection';
	const footer = (
		<>
			<Button variant="primary" onClick={handleSave} disabled={!saveReady || saving || !env.ready}>
				{saving ? (path === 'pipeline' ? 'Saving…' : 'Validating…') : 'Save'}
			</Button>
			<Button variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
		</>
	);

	const body = (
		<>
			{/* Path switch. */}
			<div style={styles.pathRow}>
				<div role="button" tabIndex={0} style={styles.pathChip(path === 'pipeline')} onClick={() => setPath('pipeline')} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') setPath('pipeline'); }}>
					From pipeline
				</div>
				<div role="button" tabIndex={0} style={styles.pathChip(path === 'direct')} onClick={() => setPath('direct')} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') setPath('direct'); }}>
					Direct
				</div>
			</div>

			{/* Error surface (validate failures, selection errors). */}
			{error && <div style={styles.bannerWrap}><Banner variant="error">{error}</Banner></div>}

			{/* Connection name (both paths; defaults applied on save). */}
			<div style={styles.field}>
				<span style={styles.fieldLabel}>Name</span>
				<input
					style={styles.input}
					value={name}
					placeholder={path === 'pipeline' ? 'Defaults to the node name' : provider ? `Defaults to ${providerTitle(provider)}` : 'Connection name'}
					onChange={(e) => setName(e.target.value)}
				/>
			</div>

			{path === 'pipeline' ? (
				<div style={styles.field}>
					<span style={styles.fieldLabel}>Database node</span>
					{(chosen || savedBinding) && (
						<div style={styles.chosenLine}>
							<span style={styles.rowGlyph}><DatabaseIcon /></span>
							{chosen
								? <span>{chosen.nodeName} · {chosen.pipelineName} ({chosen.address})</span>
								: <span>Currently {savedBinding!.nodeId} on {savedBinding!.address}; choose another node below to rebind.</span>}
						</div>
					)}
					<PipePicker
						interfaceType={DATABASE_CLASS_TYPE}
						interfaceLabel="database"
						title=""
						chooseLabel="Use"
						writeLink={false}
						selected={chosen ? { address: chosen.address, nodeId: chosen.nodeId } : savedBinding}
						onChoose={handleChoose}
					/>
				</div>
			) : (
				<>
					{/* Provider picker. */}
					<div style={styles.field}>
						<span style={styles.fieldLabel}>Database type</span>
						<div style={styles.list}>
							{dbProviders.map((p) => (
								<div
									key={p}
									role="button"
									tabIndex={0}
									style={styles.row(provider === p)}
									onClick={() => pickProvider(p)}
									onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') pickProvider(p); }}
								>
									<span style={styles.rowGlyph}><DatabaseIcon /></span>
									<span>{providerTitle(p)}</span>
									<span style={styles.rowDetail}>{p}</span>
								</div>
							))}
						</div>
					</div>

					{/* The keyring connection the node logs in with — once the
					    node's schema (and so its credential type) is known. */}
					{provider && service && (
						<div style={styles.field}>
							<span style={styles.fieldLabel}>Connection</span>
							<span style={styles.fieldHint}>The server, user and password live in a connection, which keeps them encrypted. This record names it and stores no password.</span>
							{!credentialType && <div style={styles.bannerWrap}><Banner variant="error">{providerTitle(provider)} declares no connection type, so it cannot log in.</Banner></div>}
							{namedUnusable === 'missing' && <div style={styles.bannerWrap}><Banner variant="warning">The connection this record named no longer exists. Choose another, or create a new one.</Banner></div>}
							{namedUnusable === 'read-only' && <div style={styles.bannerWrap}><Banner variant="warning">The connection this record named does not allow write, which this database node needs. Choose another, or create a new one.</Banner></div>}
							{editingHoldsPassword && <div style={styles.bannerWrap}><Banner variant="warning">This record's password is saved in your workspace settings. Saving creates a connection from it and removes it from there.</Banner></div>}
							{listError && <div style={styles.bannerWrap}><Banner variant="error">Could not read your connections: {listError}</Banner></div>}
							{credentialType && ownConnections === null && <div style={styles.listEmpty}>Loading your connections…</div>}
							{writable !== null && (
								<ToggleGroup
									wrap
									options={[...writable.map((row) => ({ id: row.id, label: row.name })), { id: NEW_CONNECTION, label: 'New connection' }]}
									value={choice}
									onChange={setChoice}
									disabled={saving}
								/>
							)}
							{readOnly.length > 0 && <span style={styles.fieldHint}>Not offered, because they do not allow write, which this database node needs: {readOnly.map((row) => row.name).join(', ')}.</span>}
							{ownConnections !== null && choice === NEW_CONNECTION && (
								<div style={styles.loginFields}>
									<PropertyField id="sql-conn-host" title="Host" required>
										<InputField id="sql-conn-host" value={login.host} placeholder="db.example.com" onChange={(e) => setLogin({ ...login, host: e.target.value })} disabled={saving} />
									</PropertyField>
									<PropertyField id="sql-conn-port" title="Port" description="Leave empty for the server's usual port.">
										<InputField id="sql-conn-port" type="number" value={login.port} onChange={(e) => setLogin({ ...login, port: e.target.value })} disabled={saving} />
									</PropertyField>
									<PropertyField id="sql-conn-user" title="User" required>
										<InputField id="sql-conn-user" value={login.user} autoComplete="off" onChange={(e) => setLogin({ ...login, user: e.target.value })} disabled={saving} />
									</PropertyField>
									<PropertyField id="sql-conn-password" title="Password" required>
										<InputField id="sql-conn-password" type="password" value={login.password} autoComplete="new-password" onChange={(e) => setLogin({ ...login, password: e.target.value })} disabled={saving} />
									</PropertyField>
									<PropertyField id="sql-conn-tls" title="TLS">
										<ToggleGroup wrap options={TLS_OPTIONS} value={login.sslmode || DEFAULT_TLS} onChange={(mode) => setLogin({ ...login, sslmode: mode })} disabled={saving} />
									</PropertyField>
								</div>
							)}
						</div>
					)}

					{/* Config form — mounts once the full schema resolves. */}
					{schemaError && <div style={styles.bannerWrap}><Banner variant="error">{schemaError}</Banner></div>}
					{provider && !service && !schemaError && <div style={styles.listEmpty}>Loading configuration…</div>}
					{provider && service?.properties && (
						<div style={page ? undefined : styles.formScroll}>
							<NodeConfigForm
								key={provider}
								ref={formRef}
								provider={provider}
								schema={{ properties: service.properties, params: service.params }}
								config={config}
								onChange={setConfig}
								onSubmit={(formData) => { void saveDirect(formData); }}
								envKeys={envKeys}
								disabled={saving}
							/>
						</div>
					)}
				</>
			)}
		</>
	);

	// Page chrome: a full document (the top-level-tab flow) — header with the
	// actions, body in its own scroll region. Modal chrome otherwise.
	if (page) {
		return (
			<div style={styles.pageRoot}>
				<ContentHeader title={title} subtitle="Connect to a database through a pipeline node or directly" actions={footer} />
				<div style={styles.pageScroll}>
					<div style={styles.pageBody}>{body}</div>
				</div>
			</div>
		);
	}

	return (
		<Modal title={title} onClose={onClose} width={560} footer={footer}>
			{body}
		</Modal>
	);
};

export default NewConnectionModal;
