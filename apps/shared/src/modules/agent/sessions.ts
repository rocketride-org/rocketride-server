// MIT License
//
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
// AGENT SESSIONS — storage layer over the user's file store (.agents tree)
// =============================================================================

/**
 * Persistence for agent chat sessions. Each controlling app's history lives
 * under `.agents/<appId>/` in the user's server-side file store:
 *
 *   .agents/<appId>/catalog.json        — the session index (id, date, title,
 *                                         group) and, for hosts that group
 *                                         their sessions, the groups
 *   .agents/<appId>/<sessionId>.json    — one full conversation
 *
 * The controlling app id is MODULE state, stamped once by
 * `AgentSession.configure()` — it namespaces history per hosting app and
 * never restricts what a session may operate on. All verbs are thin wrappers
 * over the client's fs store (writes auto-create parent directories), the
 * catalog's rewrites keep what another tab or window wrote to it, and
 * every mutation announces itself on the shell event bus via emitFsChange.
 *
 * Not host-facing: hosts go through the AgentSession class in agent.ts.
 */

import { getClient } from 'shell';
import type { ChatMessage, RocketRideClient } from 'shell';
import { emitFsChange } from '../../utils/fsNotify';
import { updateStoredJson } from '../../utils/updateStoredJson';
import { provenAbsent } from '../vfs/staging';
import type { ModelChoice } from './model';
import { deleteSamples } from './toolkits/sample';
import type { RunRecord, TurnRecord } from './turn';

// =============================================================================
// TYPES
// =============================================================================

/** One catalog row — what the sidebar session list renders. */
export interface AgentSessionMeta {
	/** The session's GUID. */
	sessionId: string;
	/** Epoch-ms creation stamp (list is rendered newest-first). */
	date: number;
	/** Display title — the first user request, truncated. */
	title: string;
	/** The group (a host-defined folder, e.g. one per agent) the session belongs to. */
	group?: string;
	/** The workspace the conversation belongs to ('' = the user's own files); unset in rows written before workspaces were recorded here, and on hosts with one workspace. */
	scopeKey?: string;
}

/**
 * One group row — a host-defined folder of sessions (the Playground keeps
 * one per agent it has opened). Hosts that never group sessions never see one.
 */
export interface AgentSessionGroup {
	/** The group's id, as the host names it (unique within the catalog). */
	id: string;
	/** Display title. */
	title: string;
	/** Optional icon URL. */
	icon?: string;
	/** Optional second line under the title (the Playground names an agent's way in). */
	subtitle?: string;
	/** Epoch-ms stamp of the last time the host touched the group. */
	date: number;
}

/** The catalog's two lists, as read. */
interface CatalogLists {
	sessions: AgentSessionMeta[];
	groups: AgentSessionGroup[];
	/** Rows with no readable id: never listed, written back as they are. */
	unreadable: { sessions: unknown[]; groups: unknown[] };
}

/**
 * One stored conversation — the session file envelope. Version 2 adds the
 * turns and the runs the conversation started. A version 1 file loads with
 * no turns and no runs, so it owns no run.
 */
export interface AgentSessionFile {
	version: 1 | 2;
	sessionId: string;
	title: string;
	date: number;
	/** Workspace-relative paths the conversation references (future context chips). */
	contextRefs: string[];
	/** The shell chat message shape verbatim — restore = initialMessages seed. */
	messages: ChatMessage[];
	/** The workspace scope the conversation runs in ('' = the user's own files); unset in files saved before scopes. */
	scopeKey?: string;
	/** Version 2: how each turn ended, linked to the row that closes it, oldest first. */
	turns?: TurnRecord[];
	/** Version 2: the pipeline runs the conversation started, which Auto may stop or restart. */
	runsStarted?: RunRecord[];
	/** The conversation's model; a file without one takes the last pick when it opens. */
	model?: ModelChoice;
	/** The group the session belongs to, when the host groups its sessions. */
	group?: string;
}

// =============================================================================
// MODULE STATE — the controlling app id
// =============================================================================

/** Root directory of all agent history in the user's file store. */
export const AGENTS_DIR = '.agents';

/** GUID shape for session ids (crypto.randomUUID output). */
export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Characters forbidden in a controlling app id (store id rules). */
const INVALID_APPID_CHARS = new Set(['/', '\\', '*', '?', '<', '>', '|', '"']);

/**
 * Whether a controlling app id satisfies the store's id rules: no path
 * separators or metacharacters, no control characters, no scope sigils
 * (`@`/`=` prefixes), no traversal. Dots WITHIN the id are fine
 * ('rocketride.pipeBuilder').
 *
 * @param appId - The candidate id.
 * @returns True when the id is storable.
 */
function isValidAppId(appId: string): boolean {
	if (!appId || appId.startsWith('@') || appId.startsWith('=') || appId.includes('..')) return false;
	for (const ch of appId) {
		if (INVALID_APPID_CHARS.has(ch) || ch.charCodeAt(0) < 0x20) return false;
	}
	return true;
}

/** The controlling app id, stamped once via configureSessions(). */
let controllingAppId: string | null = null;

/** Resolves the first time configureSessions() stamps an id — lets early
    callers wait out the host's mount order instead of racing it. */
let notifyConfigured: (() => void) | null = null;
const configuredSignal = new Promise<void>((resolve) => {
	notifyConfigured = resolve;
});

/** How long a session verb waits for the host to configure before failing
    loudly — generous for any mount order, short enough to surface a host
    that genuinely never configures. */
const CONFIGURE_WAIT_MS = 5000;

/**
 * Stamps the controlling app id that namespaces all session storage.
 * Called by AgentSession.configure() — never by hosts directly.
 *
 * @param appId - The hosting app's id (e.g. 'rocketride.pipeBuilder').
 */
export function configureSessions(appId: string): void {
	// step: enforce store id rules locally so the refusal is explicit
	if (!isValidAppId(appId)) {
		throw new Error(`Invalid controlling app id for agent sessions: '${appId}'`);
	}
	controllingAppId = appId;
	notifyConfigured?.();
}

/**
 * The configured `.agents/<appId>` directory.
 *
 * The host stamps the id from a mount effect while session consumers (e.g.
 * a restored agent conversation tab) load from their own mount effects —
 * the two race within one React commit. All verbs are async anyway, so an
 * early caller WAITS (bounded) for the stamp instead of failing on order.
 *
 * @returns The namespace directory store path.
 */
async function agentsDir(): Promise<string> {
	if (!controllingAppId) {
		await Promise.race([
			configuredSignal,
			new Promise<never>((_, reject) => setTimeout(
				() => reject(new Error('Agent sessions are not configured — call AgentSession.configure(appId) first.')),
				CONFIGURE_WAIT_MS,
			)),
		]);
	}
	return `${AGENTS_DIR}/${controllingAppId}`;
}

/**
 * The store path of one session file.
 *
 * @param sessionId - The session GUID.
 * @returns The session file store path.
 */
async function sessionPath(sessionId: string): Promise<string> {
	// step: ids are GUIDs by construction — anything else is a caller bug
	if (!UUID_RE.test(sessionId)) throw new Error(`Invalid agent session id: '${sessionId}'`);
	return `${await agentsDir()}/${sessionId}.json`;
}

/**
 * The connected client, or a loud failure — session verbs are only reachable
 * from connected UI, so a missing client is a wiring bug, not a state.
 *
 * @returns The shared RocketRideClient.
 */
function requireClient(): RocketRideClient {
	const client = getClient();
	if (!client) throw new Error('No connected client — agent sessions need the shell connection.');
	return client;
}

// =============================================================================
// CATALOG — serialized writer
// =============================================================================

// catalog.json is the single contended file, so every rewrite of this page
// queues behind the previous one; another tab's or window's rewrite is kept by
// updateStoredJson.
let catalogChain: Promise<void> = Promise.resolve();

/**
 * Reads the catalog; a missing file is an empty catalog. The PATH is the
 * caller's capture — updateCatalog queues its callback, and the controlling
 * app (the namespace) may switch before it runs; read and write must name
 * the same file.
 *
 * @param path - The catalog file's full store path.
 * @returns The catalog rows (unsorted, as stored).
 */
async function readCatalog(path: string): Promise<AgentSessionMeta[]> {
	return (await readCatalogLists(path)).sessions;
}

/**
 * Reads both catalog lists; a missing file is two empty lists. Same failure
 * rule as {@link readCatalog}: only a genuinely absent catalog is empty.
 *
 * @param path - The catalog file's full store path.
 * @returns The session rows and the group rows (unsorted, as stored).
 */
async function readCatalogLists(path: string): Promise<CatalogLists> {
	let stored: unknown;
	try {
		stored = await requireClient().fsReadJson<unknown>(path);
	} catch (err) {
		// step: ONLY a genuinely absent catalog is empty; a failed read is not
		if (!provenAbsent(err)) throw err;
	}
	return catalogLists(stored, path);
}

/** Whether a stored value is a JSON object. */
function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The lists of a stored catalog. A row with no id cannot be listed, but does
 * not hide the others.
 *
 * @param stored - The file's content; undefined when there is no file.
 * @param path - The file's store path, for the refusal.
 * @returns The lists.
 * @throws When the file is not a catalog: reading it as empty would let the next rewrite erase it.
 */
function catalogLists(stored: unknown, path: string): CatalogLists {
	if (stored === undefined) return { sessions: [], groups: [], unreadable: { sessions: [], groups: [] } };
	if (!isObject(stored) || !Array.isArray(stored.sessions) || (stored.groups !== undefined && !Array.isArray(stored.groups))) {
		throw new Error(`The conversation list could not be read: ${path} is damaged. It was not changed.`);
	}
	const isSession = (row: unknown): row is AgentSessionMeta => isObject(row) && typeof row.sessionId === 'string';
	const isGroup = (row: unknown): row is AgentSessionGroup => isObject(row) && typeof row.id === 'string';
	const sessions: unknown[] = stored.sessions;
	const groups: unknown[] = stored.groups ?? [];
	return {
		sessions: sessions.filter(isSession),
		groups: groups.filter(isGroup),
		unreadable: { sessions: sessions.filter((row) => !isSession(row)), groups: groups.filter((row) => !isGroup(row)) },
	};
}

/**
 * Queues one read-modify-write of the catalog behind all previous ones.
 * The queue survives failures: each update waits for the previous one to
 * SETTLE (a rejected link would otherwise dam the chain for the whole page
 * session), while the caller still receives its own operation's outcome.
 *
 * @param mutate - Pure transform of the current rows to the new rows.
 */
async function updateCatalog(mutate: (rows: AgentSessionMeta[]) => AgentSessionMeta[]): Promise<void> {
	return updateCatalogLists((lists) => ({ ...lists, sessions: mutate(lists.sessions) }));
}

/**
 * Queues one read-modify-write of BOTH catalog lists (the one writer behind
 * {@link updateCatalog}). Groups ride every rewrite, so a host that never
 * groups sessions never drops another host's groups; an empty group list is
 * not written at all, leaving an ungrouped catalog byte-identical.
 *
 * @param mutate - Transform of the current lists to the new lists. It may be
 *                 async, and runs again on the newer lists when another tab
 *                 or window rewrote the catalog meanwhile.
 */
async function updateCatalogLists(mutate: (lists: CatalogLists) => CatalogLists | Promise<CatalogLists>): Promise<void> {
	const path = `${await agentsDir()}/catalog.json`;
	const op = catalogChain.then(async () => {
		await updateStoredJson(requireClient(), path, async (stored) => {
			const { sessions, groups, unreadable } = await mutate(catalogLists(stored, path));
			const allGroups = [...groups, ...unreadable.groups];
			return { version: 1, sessions: [...sessions, ...unreadable.sessions], ...(allGroups.length > 0 ? { groups: allGroups } : {}) };
		});
		emitFsChange(path, 'agent');
	});
	catalogChain = op.catch(() => undefined);
	return op;
}

// =============================================================================
// SESSION FILES — serialized writer per session
// =============================================================================

// Two saves of one conversation (two requests settling close together) must
// land in the order they were made, or an older snapshot written last
// replaces the newer one; a delete must land after the writes queued before
// it. Each session's writes and deletes queue behind its previous one, as the
// catalog's do; the entry is dropped once the session is idle. Nothing queued
// here waits on the catalog queue.
const sessionChains = new Map<string, Promise<void>>();

/**
 * Queues one write (or delete) of a session's file behind that session's
 * earlier ones. Like {@link updateCatalogLists}, the queue survives failures
 * while the caller still receives its own operation's outcome.
 *
 * @param sessionId - The session GUID (the queue's key).
 * @param write - The write or delete.
 */
function queueSessionWrite(sessionId: string, write: () => Promise<void>): Promise<void> {
	const op = (sessionChains.get(sessionId) ?? Promise.resolve()).then(write);
	const settled = op.catch(() => undefined);
	sessionChains.set(sessionId, settled);
	void settled.then(() => {
		if (sessionChains.get(sessionId) === settled) sessionChains.delete(sessionId);
	});
	return op;
}

// =============================================================================
// SESSION VERBS
// =============================================================================

/** How many session files one pass of {@link getScopedSessions} reads at a time. */
const SCOPE_READS = 16;

/**
 * Every catalog row, each with its workspace where one can be told. A row written before the
 * catalog recorded workspaces takes its session file's; a file that has none (or is gone)
 * belongs to the workspace asking, from then on. A file that cannot be read leaves its row
 * unmarked, to be tried again. The marks are written back once, so each old row is read once.
 *
 * @param scopeKey - The workspace asking.
 * @param only - Mark only these sessions' rows; omitted = every unmarked row.
 * @returns The rows (unsorted), marked where possible.
 */
export async function getScopedSessions(scopeKey: string, only?: readonly string[]): Promise<AgentSessionMeta[]> {
	const rows = await readCatalog(`${await agentsDir()}/catalog.json`);
	const unmarked = rows.filter((row) => row.scopeKey === undefined && (only === undefined || only.includes(row.sessionId)));
	if (unmarked.length === 0) return rows;
	// step: read the files outside the catalog queue, a few at a time
	const marks = new Map<string, string>();
	for (let at = 0; at < unmarked.length; at += SCOPE_READS) {
		await Promise.all(
			unmarked.slice(at, at + SCOPE_READS).map(async (row) => {
				try {
					const file = await requireClient().fsReadJson<AgentSessionFile>(await sessionPath(row.sessionId));
					marks.set(row.sessionId, file?.scopeKey ?? scopeKey);
				} catch (err) {
					if (provenAbsent(err)) marks.set(row.sessionId, scopeKey);
				}
			})
		);
	}
	// step: nothing learned, so nothing written: a write tells every list to read again
	if (marks.size === 0) return rows;
	const mark = (list: AgentSessionMeta[]): AgentSessionMeta[] => list.map((row) => (row.scopeKey === undefined && marks.has(row.sessionId) ? { ...row, scopeKey: marks.get(row.sessionId) } : row));
	let resolved = mark(rows);
	await updateCatalog((fresh) => (resolved = mark(fresh))).catch((err) => {
		console.log('[AgentSession] could not record which workspace older chats belong to', err);
	});
	return resolved;
}

/**
 * Lists the available sessions, newest first.
 *
 * @param offset - Rows to skip.
 * @param count - Maximum rows to return.
 * @param group - Only this group's sessions; omitted = every group.
 * @param scopeKey - Only this workspace's sessions; omitted (a host with one workspace) = every row.
 * @returns The requested catalog page.
 */
export async function getAgentSessions(offset: number, count: number, group?: string, scopeKey?: string): Promise<AgentSessionMeta[]> {
	const rows = scopeKey === undefined ? await readCatalog(`${await agentsDir()}/catalog.json`) : (await getScopedSessions(scopeKey)).filter((r) => r.scopeKey === scopeKey);
	// step: a group narrows the list to that group's sessions; none = every row
	const kept = group === undefined ? rows : rows.filter((r) => r.group === group);
	return kept.sort((a, b) => b.date - a.date).slice(offset, offset + count);
}

/**
 * Reads one stored conversation as its raw JSON string.
 *
 * @param sessionId - The session GUID.
 * @returns The session file content.
 */
export async function getContext(sessionId: string): Promise<string> {
	return requireClient().fsReadString(await sessionPath(sessionId));
}

/**
 * Deletes a session's file, behind that session's queued writes so none of them lands after it. A file already
 * gone is not a failure: a delete whose catalog write failed is finished by deleting again.
 *
 * @param sessionId - The session GUID.
 */
function deleteSessionFile(sessionId: string): Promise<void> {
	return queueSessionWrite(sessionId, async () => {
		const path = await sessionPath(sessionId);
		try {
			await requireClient().fsDelete(path);
		} catch (err) {
			if (!provenAbsent(err)) throw err;
		}
		emitFsChange(path, 'agent');
	});
}

/**
 * Deletes one session: its file and its catalog row.
 *
 * @param sessionId - The session GUID.
 */
export async function deleteSession(sessionId: string): Promise<void> {
	await deleteSessionFile(sessionId);
	await updateCatalog((rows) => rows.filter((r) => r.sessionId !== sessionId));
	// step: the samples uploaded for this chat go with it; a failure leaves them in the user's own storage
	await deleteSamples(requireClient(), sessionId).catch(() => undefined);
}

/**
 * Writes one full conversation and, unless told not to, upserts its catalog
 * row. A host whose catalog has one writer elsewhere (a dev tool's
 * controller mount) writes the file here with `catalog: false` and sends the
 * row to that writer, which commits it with {@link saveSessionMeta}.
 *
 * @param session - The complete session file content to persist.
 * @param options - `catalog: false` writes the file only (default true).
 */
export async function saveSession(session: AgentSessionFile, options?: { catalog?: boolean }): Promise<void> {
	// step: the file write waits for this session's earlier writes (queued at
	// call time, so in call order); the catalog row keeps its own queue
	await queueSessionWrite(session.sessionId, async () => {
		const path = await sessionPath(session.sessionId);
		await requireClient().fsWriteJson(path, session);
		emitFsChange(path, 'agent');
	});
	if (options?.catalog === false) return;
	await saveSessionMeta({ sessionId: session.sessionId, date: session.date, title: session.title, ...(session.group !== undefined ? { group: session.group } : {}), ...(session.scopeKey !== undefined ? { scopeKey: session.scopeKey } : {}) });
}

/**
 * Changes one stored conversation from what is stored now, so a change another
 * tab or window wrote to it is kept (see updateStoredJson).
 *
 * @param sessionId - The session GUID.
 * @param change - From the stored file (undefined: none) to the file to store; undefined writes nothing.
 * @returns The file written, or undefined when nothing was.
 * @throws When the stored file is not a conversation; it is not changed.
 */
export async function updateSession(sessionId: string, change: (stored: AgentSessionFile | undefined) => AgentSessionFile | undefined): Promise<AgentSessionFile | undefined> {
	let written: AgentSessionFile | undefined;
	await queueSessionWrite(sessionId, async () => {
		const path = await sessionPath(sessionId);
		written = await updateStoredJson(requireClient(), path, (stored) => {
			if (stored !== undefined && (!isObject(stored) || !Array.isArray(stored.messages) || !stored.messages.every(isObject))) throw new Error(`The stored conversation could not be read: ${path} is damaged. It was not changed.`);
			return change(stored as AgentSessionFile | undefined);
		});
		if (written) emitFsChange(path, 'agent');
	});
	return written;
}

/**
 * Upserts one session's catalog row (newest first).
 *
 * @param meta - The row to store.
 */
export async function saveSessionMeta(meta: AgentSessionMeta): Promise<void> {
	await updateCatalog((rows) => [meta, ...rows.filter((r) => r.sessionId !== meta.sessionId)]);
}

// =============================================================================
// GROUP VERBS
// =============================================================================

/**
 * Lists the groups, most recently touched first.
 *
 * @returns Every group row.
 */
export async function getAgentGroups(): Promise<AgentSessionGroup[]> {
	const { groups } = await readCatalogLists(`${await agentsDir()}/catalog.json`);
	return groups.sort((a, b) => b.date - a.date);
}

/**
 * Upserts one group row.
 *
 * @param group - The group to store (its id keys the upsert).
 */
export async function saveAgentGroup(group: AgentSessionGroup): Promise<void> {
	await updateCatalogLists((lists) => ({ ...lists, groups: [group, ...lists.groups.filter((g) => g.id !== group.id)] }));
}

/**
 * Deletes one group only when it holds no session, as the catalog lists it
 * inside the rewrite: a conversation whose row committed while the caller
 * decided stays, and so does its group. Nothing else changes, and no session
 * file is touched.
 *
 * @param groupId - The group's id.
 * @returns True when the group's row was removed; false when it held a
 *          session (or had no row).
 */
export async function deleteAgentGroupIfEmpty(groupId: string): Promise<boolean> {
	let removed = false;
	await updateCatalogLists((lists) => {
		removed = false;
		// step: a session under it, read inside the queue: the group stays as it is
		if (lists.sessions.some((r) => r.group === groupId)) return lists;
		// step: an empty group's row goes
		removed = lists.groups.some((g) => g.id === groupId);
		return { ...lists, groups: lists.groups.filter((g) => g.id !== groupId) };
	});
	return removed;
}

/**
 * Deletes the named sessions of one group (their files and rows), and the
 * group's row once no session is left under it: one the caller did not name
 * (added since it read the list) stays, and so does its group.
 *
 * @param groupId - The group's id.
 * @param sessionIds - The sessions to delete with it.
 */
export async function deleteAgentGroup(groupId: string, sessionIds: readonly string[]): Promise<void> {
	const named = new Set(sessionIds);
	// One queued rewrite reads the members, deletes their files and drops their
	// rows: a save whose row commits during it is queued behind it, so the files
	// deleted and the rows removed are always the same set.
	await updateCatalogLists(async (lists) => {
		// step: the named sessions, as the catalog lists them inside the rewrite
		const members = lists.sessions.filter((r) => r.group === groupId && named.has(r.sessionId));

		// step: each session's file first (its queued writes never wait on the catalog, so this cannot deadlock)
		for (const member of members) await deleteSessionFile(member.sessionId);

		// step: then exactly those rows, and the group row when nothing else is under it
		const gone = new Set(members.map((m) => m.sessionId));
		const sessions = lists.sessions.filter((r) => !gone.has(r.sessionId));
		const kept = sessions.some((r) => r.group === groupId);
		return { ...lists, sessions, groups: kept ? lists.groups : lists.groups.filter((g) => g.id !== groupId) };
	});
}
