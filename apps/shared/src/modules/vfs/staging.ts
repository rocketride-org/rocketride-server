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
// STAGING STORE — persists staged layers per (user, host app)
// =============================================================================

/**
 * Durable home of a StagedFileSystem's layers in the user's file store:
 *
 *   .staging/<appId>/manifest.json   - the small authoritative index
 *   .staging/<appId>/blobs/<sha256>  - content-addressed, immutable blobs
 *
 * Invariant: THE MANIFEST NEVER REFERENCES A MISSING BLOB. Adding is
 * blob-first (blobs written, then the manifest); removing is manifest-first
 * (the manifest stops referencing, then blobs are deleted). A crash in
 * either window can only produce orphan blobs — harmless dead bytes that
 * gc() removes, authoritatively on every load().
 *
 * References are DERIVED by scanning the manifest; nothing stores refcounts
 * (one content-addressed blob can back any number of entries). Manifest
 * writes run through a serialized chain (same discipline as the agent
 * sessions catalog) so one store's rewrites never interleave, and each one
 * is conditioned on the stored manifest's version (the server's `ifVersion`),
 * so another tab's write that lands in between is refused by the storage
 * backend itself, never overwritten.
 *
 * Scope is per (user, host app): the user's own store tree already isolates
 * users; the appId segment isolates hosting apps (pending state is a
 * property of (user, app), not of the files).
 */

import { getClient } from 'shell';
import type { RocketRideClient } from 'shell';
import { sha256Hex } from './hash';
import type { IStagingStore, Layer, LayerEntry } from './stagedFileSystem';

// =============================================================================
// CONSTANTS + MANIFEST SHAPE
// =============================================================================

/** Root directory of all staging state in the user's file store. */
export const STAGING_DIR = '.staging';

/** Characters forbidden in an app id used as a path segment (store rules). */
const INVALID_APPID_CHARS = new Set(['/', '\\', '*', '?', '<', '>', '|', '"']);

/** Whether a read error proves the file is absent: the store's 'File not found: …', or a staged view's 'No such file: …' for a staged delete; any other error may be transient. */
export function provenAbsent(err: unknown): boolean {
	return err instanceof Error && /file not found|no such file/i.test(err.message);
}

/** The refusal of a write or delete over pending changes another tab or window changed since this store saw them. */
const CHANGED_ELSEWHERE = 'Your pending workspace changes were changed in another tab or window since this one last read them, so this change was not saved over them. Reload to take those changes; your edits here stay open until you reload.';

/** The refusal of a write or delete whose check of the stored pending changes got no answer. */
const UNCHECKED = 'The server could not be reached to check your pending workspace changes, so this change was not saved. Your edits stay open here; try again when the connection is back.';

/** Whether an error is the server's refusal of a conditional write or delete: the stored file is not at the version sent. */
function versionMismatch(err: unknown): boolean {
	return typeof err === 'object' && err !== null && (err as { code?: unknown }).code === 'STORE_VERSION_MISMATCH';
}

/**
 * A persist refused because the stored pending changes moved on since this
 * store last read or wrote them (another tab or window wrote them, R450), or
 * because they could not be checked. Nothing was written; the layers stay in
 * memory. The message says what to do.
 */
export class StagingConflictError extends Error {
	constructor(message: string) {
		super(message);
		this.name = 'StagingConflictError';
	}
}

/** How current a store's view of the stored manifest is (StagingStore.checkCurrent). */
export type StagingCurrentness = 'current' | 'changed' | 'unknown';

/** One serialized entry: content rides in blobs, identified by hash. */
interface ManifestEntry {
	kind: 'write' | 'tombstone' | 'mkdir';
	/** Hash of the staged content (write entries only). */
	contentHash?: string;
	/** Hash of the captured before-content (null = path did not exist). */
	baseHash?: string | null;
	/** Tombstone of a DIRECTORY (no content capture; anchors on existence). */
	dir?: boolean;
	stamp: number;
}

/** One serialized layer. */
interface ManifestLayer {
	id: string;
	label: string;
	sessionId?: string;
	committed?: boolean;
	entries: Record<string, ManifestEntry>;
}

/** The manifest file envelope. */
interface ManifestFile {
	version: 1;
	/** A new random id on every write, so a store can tell whether another writer changed the manifest since it last loaded or wrote it. */
	rev?: string;
	layers: ManifestLayer[];
}

// =============================================================================
// STAGING STORE
// =============================================================================

export class StagingStore implements IStagingStore {
	/** The host app id — the staging namespace segment. */
	private readonly appId: string;
	/**
	 * Optional scope segment below the app id ('' = none): staged state is a
	 * property of (user, host app, workspace scope), so a workspace rooted
	 * in a team tree keeps its layers apart from the user tree's (and from
	 * other teams'). '' preserves the pre-scope layout.
	 */
	private readonly scopeKey: string;
	/** Serialized writer chain for manifest rewrites (one per store). */
	private chain: Promise<void> = Promise.resolve();
	/** Blob hashes known to exist on the server (skip rewrites). */
	private readonly knownBlobs = new Set<string>();
	/**
	 * The `rev` of the manifest this store last loaded or wrote: null when
	 * there was no manifest, undefined when unknown (not loaded yet, or a
	 * manifest without one).
	 */
	private seenRev: string | null | undefined = undefined;
	/**
	 * The server's version of the manifest this store last loaded or wrote
	 * (an opaque string, compared for equality only), which every manifest
	 * write and the sweep's delete send as `ifVersion`, so the storage backend
	 * refuses them when another writer moved the manifest on: null when this
	 * store saw no manifest (the write then creates one only while there is
	 * none), undefined when it holds none it can vouch for (not loaded, a
	 * failed load, or a server or client that reports no versions).
	 */
	private seenVersion: string | null | undefined = undefined;
	/** Whether this server has answered a version: it has conditional writes, so a store that lost its version checks before writing. */
	private versioned = false;
	/**
	 * The `rev` of a manifest this store sent whose outcome is unknown (the
	 * write failed with no refusal: its answer may have been lost after the
	 * server stored it), or undefined. The next check reads the stored rev: this
	 * one is this store's own write, adopted; the one before it means the write
	 * never landed; any other is another tab's. Cleared once a read or a write
	 * settles which.
	 */
	private attemptedRev: string | undefined = undefined;
	/**
	 * False while this store cannot vouch for `seenRev` (R450): its load()
	 * failed short of proving the manifest absent, or a currency check got no
	 * answer (markUnverified). A persist then re-reads the stored rev first
	 * and writes only over the manifest this store last saw.
	 */
	private verified = true;

	/**
	 * Builds the store for one hosting app.
	 *
	 * @param appId - The host app id (e.g. 'rocketride.pipeBuilder').
	 * @param scopeKey - Optional workspace-scope namespace segment
	 *                   (e.g. 'team-<id>'; '' = the user tree's own staging).
	 */
	constructor(appId: string, scopeKey = '') {
		// step: enforce store id rules locally so the refusal is explicit
		if (!appId || appId.startsWith('@') || appId.startsWith('=') || appId.includes('..')
			|| [...appId].some((ch) => INVALID_APPID_CHARS.has(ch) || ch.charCodeAt(0) < 0x20)) {
			throw new Error(`Invalid staging app id: '${appId}'`);
		}
		// step: same rules for the scope segment — it rides the same path
		if (scopeKey && (scopeKey.startsWith('@') || scopeKey.startsWith('=') || scopeKey.includes('..')
			|| [...scopeKey].some((ch) => INVALID_APPID_CHARS.has(ch) || ch.charCodeAt(0) < 0x20))) {
			throw new Error(`Invalid staging scope key: '${scopeKey}'`);
		}
		this.appId = appId;
		this.scopeKey = scopeKey;
	}

	// ── Paths ────────────────────────────────────────────────────────────

	/** The app's staging root (scope-namespaced when a scope key is set). */
	private root(): string {
		return this.scopeKey ? `${STAGING_DIR}/${this.appId}/${this.scopeKey}` : `${STAGING_DIR}/${this.appId}`;
	}

	/** The manifest path. */
	private manifestPath(): string {
		return `${this.root()}/manifest.json`;
	}

	/** One blob's path. */
	private blobPath(hash: string): string {
		return `${this.root()}/blobs/${hash}`;
	}

	/** The connected client, or a loud failure (wiring bug, not a state). */
	private client(): RocketRideClient {
		const client = getClient();
		if (!client) throw new Error('No connected client — workspace staging needs the shell connection.');
		return client;
	}

	// ── IStagingStore ────────────────────────────────────────────────────

	/**
	 * Restores the persisted layers. A manifest PROVEN absent (provenAbsent)
	 * means nothing staged. Any other failure to read it throws, and the store
	 * stays unverified, so no later persist writes an empty or partial set over
	 * pending changes it could not read (R450). Runs the authoritative orphan
	 * sweep afterwards (the GC backstop).
	 *
	 * @returns The layers, or null when nothing is staged.
	 * @throws Error when the manifest could not be read (the server unreachable or refusing); nothing was changed.
	 */
	async load(): Promise<Layer[] | null> {
		const client = this.client();
		// step: unverified until this load has read everything it needs; a failure part way leaves it so
		this.verified = false;
		let manifest: ManifestFile;
		let version: string | undefined;
		try {
			({ manifest, version } = await this.readManifest(client));
		} catch (err) {
			if (provenAbsent(err)) {
				this.seenRev = null;
				this.seenVersion = null;
				this.attemptedRev = undefined;
				this.verified = true;
				return null;
			}
			this.seenRev = undefined;
			this.seenVersion = undefined;
			this.verified = false;
			throw new Error(`Your pending workspace changes could not be read from the server, so the workspace did not open: ${err instanceof Error ? err.message : String(err)}. Nothing was changed; reload when the connection is back.`);
		}
		// step: whatever this store last sent, what is stored now is what it holds
		this.attemptedRev = undefined;
		if (!Array.isArray(manifest?.layers) || manifest.layers.length === 0) {
			this.seenRev = manifest?.rev;
			this.seenVersion = version;
			this.verified = true;
			return null;
		}

		// step: collect every referenced blob hash, then bulk-read them
		const hashes = new Set<string>();
		for (const layer of manifest.layers) {
			for (const entry of Object.values(layer.entries)) {
				if (entry.contentHash) hashes.add(entry.contentHash);
				if (entry.baseHash) hashes.add(entry.baseHash);
			}
		}
		const order = [...hashes];
		const contents = new Map<string, string>();
		const decoder = new TextDecoder();
		for (let i = 0; i < order.length; i += 128) {
			const batch = order.slice(i, i + 128);
			const results = await client.fsReadMany(batch.map((h) => this.blobPath(h)));
			for (let j = 0; j < results.length; j++) {
				const r = results[j];
				if (r.ok && r.data) {
					contents.set(batch[j], decoder.decode(r.data));
					this.knownBlobs.add(batch[j]);
				}
			}
		}

		// step: rebuild in-memory layers; a missing blob voids its entry
		// (the invariant says this cannot happen short of manual tampering)
		const layers: Layer[] = [];
		for (const ml of manifest.layers) {
			const entries = new Map<string, LayerEntry>();
			for (const [path, e] of Object.entries(ml.entries)) {
				if (e.kind === 'mkdir') {
					entries.set(path, { kind: 'mkdir', stamp: e.stamp });
					continue;
				}
				const before = e.baseHash ? (contents.get(e.baseHash) ?? null) : null;
				if (e.kind === 'write') {
					const content = e.contentHash ? contents.get(e.contentHash) : undefined;
					if (content === undefined) continue;
					entries.set(path, { kind: 'write', content, before, baseHash: e.baseHash ?? null, stamp: e.stamp });
				} else {
					entries.set(path, { kind: 'tombstone', before, baseHash: e.baseHash ?? null, dir: e.dir, stamp: e.stamp });
				}
			}
			layers.push({ id: ml.id, label: ml.label, sessionId: ml.sessionId, committed: ml.committed, entries });
		}
		this.seenRev = manifest.rev;
		this.seenVersion = version;
		this.verified = true;

		// step: authoritative orphan sweep — the GC backstop on every boot
		await this.gc().catch(() => { /* orphans are harmless */ });
		return layers;
	}

	/**
	 * Persists the full layer set: blobs first, manifest last (the add-side
	 * of the invariant). Serialized so concurrent saves never interleave.
	 *
	 * @param layers - The complete current layers.
	 */
	persist(layers: readonly Layer[]): Promise<void> {
		// step: snapshot now; the chained write uses the frozen copy
		const snapshot = layers.map((l) => ({
			id: l.id,
			label: l.label,
			sessionId: l.sessionId,
			committed: l.committed,
			entries: new Map(l.entries),
		}));
		// step: the caller gets THIS write's real outcome, but the stored tail
		// is settle-recovered — one failed persist must not dam every later
		// persist/sweep/gc for the rest of the page session
		const run = this.chain.then(() => this.persistSnapshot(snapshot));
		this.chain = run.catch(() => undefined);
		return run;
	}

	/** The chained body of persist(). */
	private async persistSnapshot(layers: Layer[]): Promise<void> {
		const client = this.client();
		// step: an unverified store writes only over the manifest it last saw (R450): the write below is conditioned
		// on that manifest's version when the store holds one; without one, it re-reads the stored rev first
		if (this.needsCheck()) await this.verifyBeforeWrite(client);

		// step: write every missing blob (content + before), hashing as we go
		const manifestLayers: ManifestLayer[] = [];
		for (const layer of layers) {
			const entries: Record<string, ManifestEntry> = {};
			for (const [path, entry] of layer.entries) {
				if (entry.kind === 'mkdir') {
					entries[path] = { kind: 'mkdir', stamp: entry.stamp };
					continue;
				}
				let contentHash: string | undefined;
				if (entry.kind === 'write') {
					contentHash = await sha256Hex(entry.content);
					await this.ensureBlob(client, contentHash, entry.content);
				}
				if (entry.baseHash && entry.before !== null) {
					await this.ensureBlob(client, entry.baseHash, entry.before);
				}
				entries[path] = { kind: entry.kind, contentHash, baseHash: entry.baseHash, dir: entry.kind === 'tombstone' ? entry.dir : undefined, stamp: entry.stamp };
			}
			manifestLayers.push({ id: layer.id, label: layer.label, sessionId: layer.sessionId, committed: layer.committed, entries });
		}

		// step: manifest last — the atomic point; a crash before this line
		// leaves only orphan blobs. Conditioned on the version this store saw, so
		// another tab's write that landed since is refused by the backend
		const rev = crypto.randomUUID();
		let version: string | undefined;
		try {
			version = await this.writeManifest(client, { version: 1, rev, layers: manifestLayers } satisfies ManifestFile);
		} catch (err) {
			// step: a refusal is definite (nothing written). Any other failure has an unknown outcome: the server
			// may have stored this manifest and lost the answer. Remember its rev, hold no version, and check first
			// next time (verifyBeforeWrite adopts it when it is what is stored)
			if (!(err instanceof StagingConflictError)) {
				this.attemptedRev = rev;
				this.seenVersion = undefined;
				this.verified = false;
			}
			throw err;
		}
		this.seenRev = rev;
		this.seenVersion = version;
		this.attemptedRev = undefined;
		this.verified = true;
	}

	/**
	 * Whether a write or delete must re-read the stored rev first
	 * (verifyBeforeWrite), because the server cannot check it atomically:
	 * - a store holding a version never needs to: the backend refuses the
	 *   write or delete when the manifest moved on;
	 * - an unverified store holding none does;
	 * - a verified store holding none does when this server has versions (an
	 *   answer came back without one, so the next write would be unconditional);
	 *   against a server without them it writes as before.
	 */
	private needsCheck(): boolean {
		if (typeof this.seenVersion === 'string') return false;
		if (!this.verified) return true;
		return this.versioned && this.seenVersion === undefined;
	}

	/**
	 * Reads the stored manifest with the version of exactly what was read
	 * (undefined when there is none to condition a write on). An answer that
	 * carries the `version` key at all, even null, says this server has
	 * versions (`versioned`); a server or client from before them never does.
	 *
	 * @param client - The connected client.
	 * @returns The manifest and its version.
	 * @throws Error as the read fails ('File not found: …' when the manifest is absent).
	 */
	private async readManifest(client: RocketRideClient): Promise<{ manifest: ManifestFile; version: string | undefined }> {
		// step: a client from before versions (a host shell older than this app) reads without one
		if (typeof client.fsReadJsonVersioned !== 'function') {
			return { manifest: await client.fsReadJson<ManifestFile>(this.manifestPath()), version: undefined };
		}
		const read = await client.fsReadJsonVersioned<ManifestFile>(this.manifestPath());
		if ('version' in read) this.versioned = true;
		return { manifest: read.value, version: typeof read.version === 'string' ? read.version : undefined };
	}

	/**
	 * Writes the manifest, as `ifVersion` the version this store saw (null:
	 * only while there is none), or unconditionally when it holds none (after
	 * a check, or a verified store against a server without versions).
	 *
	 * The answer's version becomes the next condition. A server with versions
	 * that has none to tell for this write (null: a create whose bytes could
	 * not be read back) leaves the store without one but marks the server
	 * `versioned`, so the next write re-reads first (needsCheck); it never
	 * reads as a server without versions, whose writes stay unconditional.
	 *
	 * @param client - The connected client.
	 * @param manifest - The manifest to store.
	 * @returns The manifest's new version; undefined when the answer has none.
	 * @throws StagingConflictError when the backend refused it: another writer moved the manifest on. Nothing was written.
	 */
	private async writeManifest(client: RocketRideClient, manifest: ManifestFile): Promise<string | undefined> {
		const ifVersion = this.seenVersion;
		try {
			// step: a client from before versions writes as it always did (this store then holds no version)
			if (typeof client.fsWriteJsonVersioned !== 'function') {
				await client.fsWriteJson(this.manifestPath(), manifest);
				return undefined;
			}
			const version = await client.fsWriteJsonVersioned(this.manifestPath(), manifest, ifVersion === undefined ? undefined : { ifVersion });
			// step: null and a string both come from a server with versions; only undefined is one without
			if (version !== undefined) this.versioned = true;
			return typeof version === 'string' ? version : undefined;
		} catch (err) {
			if (versionMismatch(err)) throw new StagingConflictError(CHANGED_ELSEWHERE);
			throw err;
		}
	}

	/**
	 * Before an unverified store writes (R450): re-reads the stored manifest's
	 * rev, and agrees with checkCurrent about what changed:
	 * - present at the rev this store last saw: writable;
	 * - present at another rev (or without one): changed in another tab, refused;
	 * - proven absent, and this store also last saw none (seenRev null), or
	 *   never read one (seenRev undefined, its load failed): writable, there is
	 *   nothing to write over;
	 * - proven absent while this store last saw a rev: another tab committed or
	 *   discarded those changes, so writing would bring stale layers back: refused.
	 * When writable, the store is verified again and takes the version that
	 * read answered (null when proven absent), so the write that follows is
	 * conditioned on exactly what was checked: nothing can land between the
	 * check and the write on a server with versions. Otherwise nothing is written.
	 * Before a delete (sweep), a manifest proven absent is always fine: there
	 * is nothing left to delete.
	 *
	 * A write of this store whose outcome was unknown (attemptedRev) is
	 * settled here: a stored rev equal to it is this store's own write, adopted
	 * (seenRev becomes it, with the version read) and writable; any other answer
	 * is judged as above, against the manifest this store saw before.
	 *
	 * @param client - The connected client.
	 * @param deleting - True before a sweep: an absent manifest is then fine whatever this store last saw.
	 * @returns The stored rev the read found: null when proven absent.
	 * @throws StagingConflictError when the stored changes moved on, or could not be checked.
	 */
	private async verifyBeforeWrite(client: RocketRideClient, deleting = false): Promise<string | null | undefined> {
		let stored: string | null | undefined;
		let version: string | null | undefined;
		try {
			const read = await this.readManifest(client);
			stored = read.manifest?.rev;
			version = read.version;
		} catch (err) {
			if (!provenAbsent(err)) throw new StagingConflictError(UNCHECKED);
			stored = null;
			version = null;
		}
		// step: the read settles an unknown write: its rev stored is this store's own write
		const attempted = this.attemptedRev;
		this.attemptedRev = undefined;
		if (attempted !== undefined && stored === attempted) {
			this.seenRev = attempted;
			this.seenVersion = version;
			this.verified = true;
			return stored;
		}
		const writable = stored === null ? deleting || typeof this.seenRev !== 'string' : stored !== undefined && stored === this.seenRev;
		if (!writable) throw new StagingConflictError(CHANGED_ELSEWHERE);
		this.seenVersion = version;
		this.verified = true;
		return stored;
	}

	/**
	 * Marks the store unverified (R450): its view of the stored manifest could
	 * not be checked, so its next persist re-reads the stored rev first.
	 */
	markUnverified(): void {
		this.verified = false;
	}

	/**
	 * Whether this store can vouch for the manifest it last saw (R450).
	 *
	 * @returns False after a failed load or a currency check with no answer, until a write or check verifies it again.
	 */
	isVerified(): boolean {
		return this.verified;
	}

	/**
	 * Checks, in this store's turn, that the stored manifest is still the one
	 * it last saw, before a caller drops what it holds for a delete (R450: a
	 * discard checks before it drops its layers, so a refusal keeps them).
	 * Does nothing on a verified store.
	 *
	 * @throws StagingConflictError when the stored changes moved on, or could not be checked.
	 */
	verify(): Promise<void> {
		const run = this.chain.then(async () => {
			if (!this.verified) await this.verifyBeforeWrite(this.client(), true);
		});
		this.chain = run.catch(() => undefined);
		return run;
	}

	/**
	 * Whether the stored manifest is still the one this store last loaded or
	 * wrote, once its own pending writes are done, answered within a time limit
	 * (R450): 'current'; 'changed' when another writer changed or deleted it
	 * (proven); 'unknown' when it could not be told (no answer in time, or a
	 * read error that does not prove the manifest absent). The time limit runs
	 * from the call, so a write still in the queue cannot delay the answer.
	 * The queue keeps every save behind the writes ahead of the check, and
	 * waits for the check itself at most the time limit after it starts, so a
	 * read the server never answers cannot hold later saves, and a save never
	 * overtakes a persist in progress.
	 *
	 * @param timeoutMs - The longest wait for the answer.
	 * @returns The answer.
	 */
	checkCurrent(timeoutMs: number): Promise<StagingCurrentness> {
		const check = async (): Promise<StagingCurrentness> => {
			let rev: string | null | undefined;
			try {
				rev = (await this.client().fsReadJson<ManifestFile>(this.manifestPath()))?.rev;
			} catch (err) {
				if (!provenAbsent(err)) return 'unknown';
				rev = null;
			}
			return rev !== undefined && rev === this.seenRev ? 'current' : 'changed';
		};
		// step: the caller's deadline starts now, whatever the queue holds. The check runs in its turn
		// behind earlier writes; the queue moves on when it answers or at the deadline, whichever is
		// first: a check only reads, so a later write may pass one that never answered, and must,
		// or a read the server never answers would hold every later save of this store for good
		let timer: ReturnType<typeof setTimeout> | undefined;
		const limit = new Promise<StagingCurrentness>((resolve) => {
			timer = setTimeout(() => resolve('unknown'), timeoutMs);
		});
		const before = this.chain;
		const checked = before.then(check);
		const answer = Promise.race([checked, limit]).finally(() => clearTimeout(timer));
		// step: the queue still waits for every write ahead of the check (a later save never overtakes a
		// persist in progress); only the check itself stops holding it, once it has had its time limit
		let queueTimer: ReturnType<typeof setTimeout> | undefined;
		const checkGivenUp = before.then(
			() =>
				new Promise<void>((resolve) => {
					queueTimer = setTimeout(resolve, timeoutMs);
				})
		);
		this.chain = Promise.race([checked, checkGivenUp]).then(
			() => clearTimeout(queueTimer),
			() => clearTimeout(queueTimer)
		);
		return answer;
	}

	/** Writes a blob unless this session already knows it exists. */
	private async ensureBlob(client: RocketRideClient, hash: string, content: string): Promise<void> {
		if (this.knownBlobs.has(hash)) return;
		await client.fsWriteString(this.blobPath(hash), content);
		this.knownBlobs.add(hash);
	}

	/**
	 * Deletes this store's staging state — nothing staged remains. Deletes
	 * the manifest (references) FIRST, then the blobs. Deliberately NOT a
	 * recursive delete of root(): scope-namespaced stores nest under the
	 * app's staging directory (.staging/<appId>/team-<id>/...), so the
	 * user-scope store's root CONTAINS them — sweeping it whole would
	 * destroy other scopes' pending state.
	 *
	 * A store that saw no manifest and wrote none since (seenRev null, no
	 * attempted write) has nothing of its own stored, so it deletes nothing: a
	 * manifest there now is another tab's, and so are the blobs it names. A
	 * store whose create had an unknown outcome checks first: its own manifest
	 * stored is deleted, none stored means nothing to delete, another tab's is
	 * refused (StagingConflictError) and the caller keeps its layers.
	 *
	 * The blobs go only once THIS sweep deleted the manifest. A manifest proven
	 * absent (before the delete, or by its refusal or not-found) means nothing
	 * of this store's is left to delete: the sweep deletes nothing more, not the
	 * manifest path and not the blobs, since another tab may have created a
	 * manifest and its blobs since that read. Blobs it leaves behind are orphans,
	 * harmless until the next load's sweep. Any other failure of the delete is
	 * refused (StagingConflictError, retryable) before anything else is touched,
	 * and the store checks again next time.
	 */
	async sweep(): Promise<void> {
		// step: same settle-recovered tail as persist()
		const run = this.chain.then(async () => {
			// step: nothing of this store's is stored; whatever is there belongs to another tab
			if (this.seenRev === null && this.attemptedRev === undefined) return;
			const client = this.client();
			// step: an unverified store deletes only the manifest it last saw (R450): a delete
			// would otherwise take another tab's newer changes with it. Holding that manifest's
			// version, the delete itself is conditioned on it; holding none, it re-reads first
			if (this.needsCheck()) {
				const stored = await this.verifyBeforeWrite(client, true);
				// step: proven absent (an unknown create that never landed, or a delete retried after its answer
				// was lost): nothing of this store's is stored. Nothing more is deleted, the blobs neither: another
				// tab may have created a manifest and its blobs since the read
				if (stored === null) return this.sweptNothingLeft();
			}
			const ifVersion = typeof this.seenVersion === 'string' ? this.seenVersion : undefined;
			try {
				await client.fsDelete(this.manifestPath(), ifVersion === undefined ? undefined : { ifVersion });
			} catch (err) {
				// step: refused (the manifest moved on, or is gone: a conditional delete of a file gone is refused
				// too): a manifest proven gone ends the sweep with nothing more deleted; anything else is refused
				if (versionMismatch(err)) {
					await this.settleRefusedDelete(client);
					return this.sweptNothingLeft();
				}
				if (provenAbsent(err)) return this.sweptNothingLeft();
				// step: the delete may not have happened: keep what this store saw, check again next time
				this.seenVersion = undefined;
				this.verified = false;
				throw new StagingConflictError(UNCHECKED);
			}
			this.seenRev = null;
			this.seenVersion = null;
			this.attemptedRev = undefined;
			try {
				await client.fsRmdir(`${this.root()}/blobs`, true);
			} catch {
				/* already gone */
			}
			this.knownBlobs.clear();
		});
		this.chain = run.catch(() => undefined);
		return run;
	}

	/**
	 * Ends a sweep that proved the manifest absent: nothing of this store's is
	 * stored, so it holds none, and nothing more is deleted (blobs left behind
	 * are orphans, removed by the next load's sweep).
	 */
	private sweptNothingLeft(): void {
		this.seenRev = null;
		this.seenVersion = null;
		this.attemptedRev = undefined;
	}

	/**
	 * Settles a conditional manifest delete the server refused: the manifest
	 * moved on (another tab wrote it), or it is gone (a conditional delete of a
	 * file gone is refused too). Reads it once: proven absent is the delete's
	 * goal already reached, and the sweep goes on; present is another tab's
	 * manifest, refused; no answer is refused as unchecked, and the store checks
	 * again next time.
	 *
	 * @param client - The connected client.
	 * @throws StagingConflictError unless the manifest is proven absent.
	 */
	private async settleRefusedDelete(client: RocketRideClient): Promise<void> {
		try {
			await this.readManifest(client);
		} catch (err) {
			if (provenAbsent(err)) return;
			this.seenVersion = undefined;
			this.verified = false;
			throw new StagingConflictError(UNCHECKED);
		}
		throw new StagingConflictError(CHANGED_ELSEWHERE);
	}

	/**
	 * Whether the manifest is still the one this store last loaded or wrote,
	 * once this store's own pending writes are done. False when another
	 * writer (a second tab, or a second store over the same namespace)
	 * changed or deleted it since, and when that cannot be told.
	 */
	isCurrent(): Promise<boolean> {
		const run = this.chain.then(async () => {
			let rev: string | null | undefined;
			try {
				rev = (await this.client().fsReadJson<ManifestFile>(this.manifestPath()))?.rev;
			} catch (err) {
				if (!provenAbsent(err)) return false;
				rev = null;
			}
			return rev !== undefined && rev === this.seenRev;
		});
		this.chain = run.then(
			() => undefined,
			() => undefined
		);
		return run;
	}

	/**
	 * Removes blobs the manifest no longer references (remove-side of the
	 * invariant: the manifest was rewritten first). Best-effort per blob —
	 * failures leave orphans for the next load()'s authoritative pass.
	 */
	async gc(): Promise<void> {
		// step: through the serialized chain — an unserialized GC can read the
		// OLD manifest while a persist is mid-flight, see its fresh blob as
		// unreferenced, and delete it right before the new manifest lands
		const run = this.chain.then(() => this.gcNow());
		this.chain = run.catch(() => undefined);
		return run;
	}

	/** The chained GC body — never runs concurrently with persist/sweep. */
	private async gcNow(): Promise<void> {
		const client = this.client();

		// step: derive the referenced set from the manifest — never stored
		const referenced = new Set<string>();
		try {
			const manifest = await client.fsReadJson<ManifestFile>(this.manifestPath());
			for (const layer of manifest?.layers ?? []) {
				for (const entry of Object.values(layer.entries)) {
					if (entry.contentHash) referenced.add(entry.contentHash);
					if (entry.baseHash) referenced.add(entry.baseHash);
				}
			}
		} catch (err) {
			// step: only a PROVEN-absent manifest means every blob is an
			// orphan; a transient read failure must not empty the referenced
			// set and delete blobs the manifest still names (load() would
			// then drop those staged writes)
			if (!provenAbsent(err)) return;
		}

		// step: list blobs and delete the unreferenced remainder
		let names: string[] = [];
		try {
			const { entries } = await client.fsListDir(`${this.root()}/blobs`);
			names = entries.filter((e) => e.type === 'file').map((e) => e.name);
		} catch {
			return;
		}
		for (const name of names) {
			if (referenced.has(name)) continue;
			try {
				await client.fsDelete(this.blobPath(name));
				this.knownBlobs.delete(name);
			} catch {
				/* orphan survives until the next pass */
			}
		}
	}
}
