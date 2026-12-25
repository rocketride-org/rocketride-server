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
// DATABASE EDITOR — add or edit a saved database, two paths
// =============================================================================
//
// "From pipeline": the shared pipe picker (plan 3.6): the pipelines
// published to the caller and their teams, a store search, or a typed
// address, then the picked pipe's `database` nodes from `interfaces()`.
// Never the running tasks. The choice binds the saved database, so the
// picker writes nothing into the URL here.
//
// "Direct": pick the database type (a catalog node carrying the `database`
// classType), then the keyring connection its node logs in with, by name,
// with the shell's ConnectionField for the node's connection type: every
// connection the person can see, their own, their team's and the
// workspace's. Adding, viewing and editing a connection opens the shell's
// ConnectionPane over this editor. Then the database on that connection,
// unless the connection names it (ClickHouse's): that node has no setting for
// the database, and none is asked for. The record keeps the connection's type
// and name, whose it was when saved, and the database it was given; never a
// host, a login or a keyring row id. Save checks
// the node with the server first: a connection that cannot serve it (the
// name not found, disabled, or not allowing the database or writing) says
// so in the node's sentence with the one button that fixes it, as the node
// screen says it (the shared `nodeSaveVerdictOf`), and nothing is saved.
// =============================================================================

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import {
	Banner, Button, ConnectionField, ConnectionManager, ConnectionPane, ContentHeader, InputField, Modal, PIPELINE_SCHEMA_VERSION, PropertyField, ToggleGroup,
	findConnection, initialConnection, useConnections,
} from 'shell';
import type { ConnectionPaneRequest, IConnection, IConnectionType } from 'shell';
import { PipePicker } from 'shared/components/pipe-picker';
import type { IPipeChoice } from 'shared/components/pipe-picker';
import { nodeSaveVerdictOf } from 'shared/tools/pipelines/connectionCheck';
import type { IConnectionAction } from 'shared/tools/pipelines/connectionCheck';
import { validatedOrRefusal } from 'shared/tools/pipelines/validationRefusal';
import {
	DATABASE_CLASS_TYPE, commitThenFinish, credentialTypeOfService, databaseOnConnection, databaseSettingOf, directNodeConfig, directNodeId, endpointFromChoice, newDatabaseId, runOneSave, sessionRecordId, upsertSavedDatabase,
} from '../connect';
import { useSqlEnv } from '../sqlEnv';
import type { DirectDatabase, OutdatedDatabase, SqlEndpoint, SavedDatabase } from '../connect';
import { DatabaseIcon } from '../icons';

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * The catalog nodes a direct database may configure: every service carrying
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
	'rocketride.db_mysql': 'MySQL',
	'rocketride.db_postgres': 'PostgreSQL',
	'rocketride.db_clickhouse': 'ClickHouse',
};

/** The two ways a saved database reaches a database. */
const PATH_OPTIONS: Array<{ id: 'pipeline' | 'direct'; label: string }> = [
	{ id: 'pipeline', label: 'From pipeline' },
	{ id: 'direct', label: 'Direct' },
];

/** What the editor says of an outdated record being set up again. */
export const OUTDATED_EDITOR_TEXT = 'This database was saved by an older version of SQL Explorer, and none of its settings are used. Set it up again here: saving replaces it.';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The editor's root: the containing block of the connection screen. */
	root: {
		position: 'relative',
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minHeight: 0,
		minWidth: 0,
	} as CSSProperties,

	/** Path switch row (From pipeline / Direct). */
	pathRow: {
		marginBottom: 14,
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

	/** Muted state line. */
	listEmpty: {
		padding: 14,
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	bannerWrap: {
		marginBottom: 12,
	} as CSSProperties,

	/** The connection's sentence beside the button that opens the connection screen. */
	noticeRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
	} as CSSProperties,

	noticeText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// ── Page chrome (the top-level-tab flow) ─────────────────────────────────

	/** The page's single scroll region. */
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
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link DatabaseEditor}. */
export interface DatabaseEditorProps {
	/** The database being edited, or null to create a new one. */
	editing: SavedDatabase | null;
	/** An outdated record being set up again: the form starts empty, and the save replaces it. */
	outdated?: OutdatedDatabase | null;
	/** Close the editor (saved or cancelled). */
	onClose: () => void;
	/** Called with the saved record (id included) after a save. */
	onSaved?: (saved: SavedDatabase) => void;
	/**
	 * Commits the record to the saved-database list, settling with the
	 * write: the editor reports a save and closes only once it is through,
	 * and a rejection keeps it open with the error. Defaults to the local
	 * store (owner realms). Isolated editor documents pass the controller's
	 * `sql.saveDatabase` op, so the commit executes in the OWNER realm
	 * (see savedDatabases.ts ownership) and its reply carries the write's
	 * outcome back.
	 */
	commit?: (db: SavedDatabase) => Promise<void>;
	/** Render as a full document page (ContentHeader + body) instead of a
	 *  modal — the top-level-tab flow. */
	page?: boolean;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The add/edit database editor: the pipe-picker path and the direct path
 * behind one path switch.
 *
 * @param props - {@link DatabaseEditorProps}.
 */
const DatabaseEditor: React.FC<DatabaseEditorProps> = ({ editing, outdated = null, onClose, onSaved, commit = upsertSavedDatabase, page = false }) => {
	const env = useSqlEnv();
	const { connections, types, status: connectionsStatus } = useConnections();
	const direct = editing?.mode === 'direct' ? editing : null;

	// ── Shared state ─────────────────────────────────────────────────────────
	const [path, setPath] = useState<'pipeline' | 'direct'>(editing?.mode ?? 'pipeline');
	const [name, setName] = useState(editing?.name ?? '');
	const [error, setError] = useState('');
	const [saving, setSaving] = useState(false);
	// Whether a save is waiting on its write (runOneSave)
	const saveInFlight = useRef(false);
	// A new record's id for this editor session (sessionRecordId): a retried save updates, never duplicates
	const newRecordId = useRef<string | null>(null);
	// The id the save writes over: the edited record's, or the outdated one's it replaces
	const savedId = editing?.id ?? outdated?.id;

	// ── Pipeline path: the pipe picker's choice ──────────────────────────────
	// The node chosen in the picker; an edited database keeps its saved
	// binding until another node is chosen.
	const [chosen, setChosen] = useState<SqlEndpoint | null>(null);
	const savedBinding = editing?.mode === 'pipeline' ? { address: editing.address, nodeId: editing.nodeId } : null;
	const handleChoose = useCallback((choice: IPipeChoice) => {
		setError('');
		setChosen(endpointFromChoice(choice));
	}, []);

	// ── Direct path: the database type, its connection type, the connection and database ──
	const [provider, setProvider] = useState<string | null>(direct?.provider ?? null);
	// The picked node's full service definition, the connection type it takes and the setting it holds its database in; undefined while it is read
	const [declared, setDeclared] = useState<{ service: unknown; type: string | undefined; setting: string | null } | undefined>(undefined);
	const [readError, setReadError] = useState('');
	const [connectionName, setConnectionName] = useState<string | undefined>(direct?.connection.name);
	const [database, setDatabase] = useState(direct?.database ?? '');
	// The connection screen open over this editor, or null
	const [pane, setPane] = useState<ConnectionPaneRequest | null>(null);
	// Why the last Save stopped at the connection, and the one button that fixes it, or null
	const [notice, setNotice] = useState<{ text: string; action: IConnectionAction | null } | null>(null);

	// Provider titles from the cached services summary (fallback map until it
	// arrives — the summary fetch is lazy and connection-scoped).
	const providerTitle = useCallback((p: string): string => {
		const { services } = ConnectionManager.getInstance().getCachedServices();
		const entry = services[p] as { title?: string } | undefined;
		return entry?.title ?? PROVIDER_TITLES[p] ?? p;
	}, []);

	// The connection type the picked node takes and the setting it holds its
	// database in, read from its full service definition.
	useEffect(() => {
		if (!provider || !env.ready) { setDeclared(undefined); return; }
		let alive = true;
		setDeclared(undefined);
		setReadError('');
		void (async () => {
			try {
				const service = await env.getService(provider);
				if (alive) setDeclared({ service, type: credentialTypeOfService(service), setting: databaseSettingOf(service) });
			} catch (err) {
				if (alive) setReadError(err instanceof Error ? err.message : String(err));
			}
		})();
		return () => { alive = false; };
	}, [provider, env]);

	// A node with no setting of its own for the database that opens the one
	// its connection names (ClickHouse, databaseOnConnection) is asked for no
	// database. A node with neither is not offered: its connection is not
	// asked for and Save stays off. Undefined while the schema, or the
	// connection types it needs, are read.
	const databaseSetting = declared?.setting ?? null;
	const connectionType = declared?.type ? types.find((t: IConnectionType) => t.type === declared.type) : undefined;
	const onConnection = !!declared?.type && databaseOnConnection(declared.service, connectionType?.fields);
	const credentialType: string | null | undefined = declared === undefined || (declared.type && !databaseSetting && connectionsStatus === 'loading')
		? undefined
		: declared.type && (databaseSetting || onConnection) ? declared.type : null;
	const typeError = readError || (!provider || credentialType !== null ? ''
		: !declared?.type ? `${providerTitle(provider)} declares no connection type, so it cannot log in.`
			: `${providerTitle(provider)} names no setting for the database it opens, so it cannot be opened directly.`);

	// A new record starts on the connection a newly dropped node would get:
	// the type's standard name when one of it is available, else the only one
	useEffect(() => {
		if (!credentialType || connectionName !== undefined) return;
		const offered = initialConnection(types.find((t: IConnectionType) => t.type === credentialType), connections);
		if (offered !== undefined) setConnectionName(offered);
	}, [credentialType, connectionName, types, connections]);

	// ── Save paths ───────────────────────────────────────────────────────────

	/**
	 * Persists the pipeline-bound record from the chosen node. One save at a
	 * time: Save is disabled while the write is pending, so a second click
	 * cannot save a second record, and a refused write lets Save run again.
	 */
	const savePipeline = useCallback(() => runOneSave(saveInFlight, setSaving, async () => {
		if (!chosen) {
			// Nothing new chosen: an edited database keeps its binding and
			// takes the new name.
			if (editing?.mode === 'pipeline') {
				const kept: SavedDatabase = { ...editing, name: name.trim() || editing.name };
				await commitThenFinish(commit, kept, { onSaved, onClose, onError: setError });
				return;
			}
			setError('Choose a database node.');
			return;
		}
		const record: SavedDatabase = {
			id: sessionRecordId(newRecordId, savedId, newDatabaseId),
			mode: 'pipeline' as const,
			name: name.trim() || chosen.nodeName,
			address: chosen.address,
			pipelineName: chosen.pipelineName,
			nodeId: chosen.nodeId,
		};
		await commitThenFinish(commit, record, { onSaved, onClose, onError: setError });
	}), [chosen, name, editing, savedId, commit, onClose, onSaved]);

	/**
	 * Checks the direct record's node with the server, then persists the
	 * record: the connection by type and name, whose the name finds, and the
	 * database. One save at a time, as the pipeline path.
	 */
	const saveDirect = useCallback(() => runOneSave(saveInFlight, setSaving, async () => {
		try {
			// Step 1: what the record names
			if (!provider) throw new Error('Choose the database type.');
			if (!credentialType) throw new Error(typeError || `${providerTitle(provider)} declares no connection type, so it cannot log in.`);
			const found = connectionName ? findConnection(connections, credentialType, connectionName) : undefined;
			if (!found) throw new Error('Name the connection this database logs in with.');
			// The database is the record's only when the node has a setting for it; else the connection names it
			const db = databaseSetting ? database.trim() : '';
			if (databaseSetting && !db) throw new Error('Name the database on this connection.');
			const record: DirectDatabase = {
				id: sessionRecordId(newRecordId, savedId, newDatabaseId),
				mode: 'direct',
				name: name.trim() || db || found.name,
				provider,
				connection: { type: credentialType, name: found.name, level: found.level.kind },
				...(db ? { database: db } : {}),
			};

			// Step 2: the node as the temp pipeline runs it, checked with the
			// server: its settings, and whether its connection serves it. The
			// `ui` block is canvas bookkeeping the validator ignores, but
			// IProjectComponent requires it structurally.
			if (env.ready) {
				const nodeId = directNodeId(provider);
				const payload = {
					version: PIPELINE_SCHEMA_VERSION,
					component: {
						id: nodeId,
						provider,
						config: directNodeConfig(record, databaseSetting),
						ui: { position: { x: 0, y: 0 }, measured: { width: 0, height: 0 }, nodeType: 'service' },
					},
				};
				const resp = await validatedOrRefusal(() => env.validate(payload as unknown as Record<string, unknown>));
				const verdict = nodeSaveVerdictOf(resp, nodeId, { credentials: { type: credentialType, label: providerTitle(provider) } }, directNodeConfig(record, databaseSetting), connections, provider);
				if (verdict.kind === 'connection') {
					setNotice({ text: verdict.text, action: verdict.action });
					return;
				}
				if (verdict.kind === 'errors') throw new Error(verdict.text);
			}

			// Step 3: reported saved, and closed, only once the write is through
			await commitThenFinish(commit, record, { onSaved, onClose, onError: setError });
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err));
		}
	}), [provider, credentialType, databaseSetting, typeError, connectionName, connections, database, name, savedId, env, commit, onClose, onSaved, providerTitle]);

	/** Footer Save — routes to the active path. */
	const handleSave = useCallback(() => {
		setError('');
		setNotice(null);
		void (path === 'pipeline' ? savePipeline() : saveDirect());
	}, [path, savePipeline, saveDirect]);

	/**
	 * Picks the direct path's database type. The connection is of the type's
	 * own connection type, so a new type starts with none picked.
	 *
	 * @param p - The provider picked.
	 */
	const pickProvider = useCallback((p: string) => {
		setProvider(p);
		setConnectionName(undefined);
	}, []);

	/**
	 * The connection screen saved a connection: one added or overridden
	 * becomes the record's, and a rename of the picked one follows it.
	 *
	 * @param saved - The connection as saved.
	 * @param request - What the screen was opened on.
	 */
	const onPaneSaved = useCallback((saved: IConnection, request: ConnectionPaneRequest) => {
		setPane(null);
		setNotice(null);
		if (request.mode === 'add' || request.mode === 'override') {
			setConnectionName(saved.name);
			return;
		}
		const before = connections.find((c: IConnection) => c.id === request.connectionId);
		if (before && connectionName && before.name.toLowerCase() === connectionName.toLowerCase()) setConnectionName(saved.name);
	}, [connections, connectionName]);

	// No list-readiness gate here: commits run in (or are queued for) the
	// OWNER realm's loaded store, so a save can never land on a half-loaded
	// list whatever this document's own read state is.
	const saveReady = path === 'pipeline'
		? chosen !== null || savedBinding !== null
		: provider !== null && !!credentialType && !!connectionName && (!databaseSetting || database.trim() !== '');

	// Database providers, stable order. Read now and again whenever the
	// catalog is (re)delivered: the editor can mount before the first
	// services response, when the cache is empty.
	const [dbProviders, setDbProviders] = useState<string[]>(() => databaseProviders(ConnectionManager.getInstance().getCachedServices().services));
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		setDbProviders(databaseProviders(cm.getCachedServices().services));
		return cm.on('shell:servicesUpdated', ({ services }) => setDbProviders(databaseProviders(services)));
	}, []);

	// ── Render ───────────────────────────────────────────────────────────────

	const title = editing ? 'Edit database' : outdated ? `Set up ${outdated.name} again` : 'New database';
	const footer = (
		<>
			<Button variant="primary" onClick={handleSave} disabled={!saveReady || saving || !env.ready}>
				{saving ? (path === 'pipeline' ? 'Saving…' : 'Checking…') : 'Save'}
			</Button>
			<Button variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
		</>
	);

	const body = (
		<>
			{/* An outdated record: nothing of it is used. */}
			{outdated && <div style={styles.bannerWrap}><Banner variant="warning">{OUTDATED_EDITOR_TEXT}</Banner></div>}

			{/* Path switch. */}
			<div style={styles.pathRow}>
				<ToggleGroup options={PATH_OPTIONS} value={path} onChange={setPath} disabled={saving} aria-label="How SQL Explorer reaches the database" />
			</div>

			{/* Error surface (validate failures, selection errors). */}
			{error && <div style={styles.bannerWrap}><Banner variant="error">{error}</Banner></div>}

			{/* What stops the connection from serving the database, and the one button that fixes it. */}
			{notice && (
				<div style={styles.bannerWrap}>
					<Banner variant="error">
						<div style={styles.noticeRow}>
							<span style={styles.noticeText}>{notice.text}</span>
							{notice.action && (
								<Button variant="secondary" small onClick={() => setPane(notice.action!.request)}>
									{notice.action.label}
								</Button>
							)}
						</div>
					</Banner>
				</div>
			)}

			{path === 'pipeline' ? (
				<PropertyField id="sql-db-node" title="Database node">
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
				</PropertyField>
			) : (
				<>
					{/* The database type: one option per catalog database node. */}
					<PropertyField id="sql-db-type" title="Database type" required>
						<ToggleGroup wrap options={dbProviders.map((p) => ({ id: p, label: providerTitle(p) }))} value={provider ?? ''} onChange={pickProvider} disabled={saving} aria-label="Database type" />
					</PropertyField>

					{typeError && <div style={styles.bannerWrap}><Banner variant="error">{typeError}</Banner></div>}
					{provider && credentialType === undefined && !typeError && <div style={styles.listEmpty}>Reading {providerTitle(provider)}…</div>}

					{/* The keyring connection the node logs in with, by name, and the database on it. */}
					{credentialType && (
						<>
							<ConnectionField
								type={credentialType}
								value={connectionName}
								onChange={setConnectionName}
								onOpenPane={(request) => setPane(provider ? { ...request, service: provider } : request)}
								disabled={saving}
								description={databaseSetting
									? 'The server, user and password live in this connection, which keeps them encrypted. SQL Explorer keeps only its name, never the password.'
									: 'The server, user, password and the database to open live in this connection, which keeps them encrypted. SQL Explorer keeps only its name, never the password.'}
							/>
							{/* A node whose connection names the database is asked for none. */}
							{databaseSetting && (
								<PropertyField id="sql-db-database" title="Database" required description="The database on this connection. The connection must allow it.">
									<InputField id="sql-db-database" value={database} onChange={(e) => setDatabase(e.target.value)} disabled={saving} />
								</PropertyField>
							)}
						</>
					)}
				</>
			)}

			{/* The label (both paths; defaults applied on save). */}
			<PropertyField id="sql-db-label" title="Label in the sidebar">
				<InputField
					id="sql-db-label"
					value={name}
					placeholder={path === 'pipeline' ? 'Defaults to the node name' : credentialType && !databaseSetting ? 'Defaults to the connection name' : 'Defaults to the database name'}
					onChange={(e) => setName(e.target.value)}
					disabled={saving}
				/>
			</PropertyField>
		</>
	);

	// The connection screen opens over this editor, contained in it.
	const connectionPane = <ConnectionPane request={pane} onClose={() => setPane(null)} onSaved={onPaneSaved} onDeleted={() => setPane(null)} />;

	// Page chrome: a full document (the top-level-tab flow) — header with the
	// actions, body in its own scroll region. Modal chrome otherwise.
	if (page) {
		return (
			<div style={styles.root}>
				<ContentHeader title={title} subtitle="Open a database directly or through one of your pipelines" actions={footer} />
				<div style={styles.pageScroll}>
					<div style={styles.pageBody}>{body}</div>
				</div>
				{connectionPane}
			</div>
		);
	}

	return (
		<Modal title={title} onClose={onClose} width={560} footer={footer}>
			<div style={styles.root}>
				{body}
				{connectionPane}
			</div>
		</Modal>
	);
};

export default DatabaseEditor;
