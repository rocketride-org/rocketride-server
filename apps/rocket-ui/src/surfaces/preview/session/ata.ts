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
// ATA — automatic type acquisition for the App Builder editor
// =============================================================================

/**
 * Editor-types engine: @typescript/ata (the TS Playground's acquisition
 * engine) watches the session's source text, extracts its imports, downloads
 * each package's .d.ts graph from jsDelivr, and the files register as Monaco
 * extraLibs at their real node_modules paths — types appear as the user
 * types the import, no declaration required first.
 *
 * Scope boundaries:
 *
 *  - EDITOR ONLY. Runtime module resolution still rides the declared
 *    package.json dependencies through the lock map (deps.ts); an import
 *    that type-checks here but is undeclared still fails to link, and the
 *    linker's marker + add-to-dependencies quick fix remains the bridge.
 *  - The toolchain (typescript + @typescript/ata) loads as a LAZY dynamic
 *    chunk on first use — the App Builder pays for it, the main bundle
 *    does not.
 *  - Downloads cache in IndexedDB per URL (the 'dts' store), so a revisit
 *    acquires from disk, not the network.
 */

import type { TypescriptSetupHandle } from 'shared/components/monaco';
import { cacheGet, cachePut } from './idbCache';
import { RESERVED_SHARES } from './linker';

// =============================================================================
// TYPES
// =============================================================================

/** One session's acquisition engine. */
export interface AtaEngine {
	/**
	 * Schedules an acquisition pass over one source file (debounced; the
	 * supplier is read at fire time so the pass sees the latest content).
	 */
	enqueue: (key: string, getSource: () => string) => void;
	/**
	 * Drops the work enqueued so far, and the engine stays usable: every file waiting for the debounced
	 * pass is forgotten and that pass does not run. A pass already started requests nothing more from
	 * here on and registers nothing it still receives; a request it already sent finishes unread. A file
	 * enqueued after this is acquired as usual, packages the dropped work left half-fetched included.
	 */
	cancel: () => void;
	/** Cancels pending work and detaches (registered libs die with the tsHandle). */
	dispose: () => void;
}

/** The acquisition function @typescript/ata hands back; it settles once the pass's downloads end. */
type AcquireFn = (sourceCode: string) => Promise<void>;

/** The lazily loaded toolchain: TypeScript and @typescript/ata's setup. */
interface Toolchain {
	readonly typescript: typeof import('typescript');
	readonly setupTypeAcquisition: typeof import('@typescript/ata').setupTypeAcquisition;
}

/**
 * One @typescript/ata setup. It remembers every package it started, so a package a cancelled pass left
 * half-fetched would never be fetched by it again: a cancel that catches a pass running retires it.
 */
interface Acquirer {
	readonly acquire: AcquireFn;
	/** The engine generation it serves; once cancel() moves past it, it requests and registers nothing more. */
	generation: number;
	/** Its passes not yet settled. */
	running: number;
	/** The fetches it was given, against ATA_MAX_REQUESTS. */
	requests: number;
}

/** Keystroke settle time before a pass runs. */
const ATA_DEBOUNCE_MS = 1000;

/**
 * Packages the platform already types in the editor (typesFeed registers
 * shell and rocketride, typescriptSetup bundles React's). npm's copies are
 * other versions at the same node_modules paths, and npm rocketride's types
 * pull in thousands of database-driver files.
 */
const PLATFORM_PACKAGES = new Set(RESERVED_SHARES.map((specifier) => specifier.split('/')[0]));

/** The package in a jsDelivr URL: .../npm/<name>[@<version>][/<file>]. */
const JSDELIVR_PACKAGE = /\/npm\/((?:@[^/@]+\/)?[^/@]+)/;

/**
 * Most fetches one session gives ATA. ATA starts every download at once and
 * Chromium refuses requests past about 1,350 in flight on a page. Cache hits
 * count too, because each one still registers an editor lib.
 */
const ATA_MAX_REQUESTS = 1000;

// =============================================================================
// FETCH (IndexedDB-cached)
// =============================================================================

/**
 * A fetch for ATA whose successful text responses cache in IndexedDB —
 * jsDelivr metadata and .d.ts bodies are immutable enough that a cache hit
 * beats a revalidation every time. Platform packages answer 404 without a
 * request, which makes ATA drop them.
 *
 * @param input - The request URL.
 * @param init - Request init (ATA passes none that matter for caching).
 * @param live - Whether the pass asking still wants the file; asked again after the cache miss, so a
 *   pass cancelled while the cache was read sends no request.
 * @returns The (possibly cache-served) response.
 */
async function cachedFetch(input: RequestInfo | URL, init: RequestInit | undefined, live: () => boolean): Promise<Response> {
	const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
	// ahead of the cache, which can hold platform files from older builds
	const name = JSDELIVR_PACKAGE.exec(url)?.[1];
	if (name !== undefined && PLATFORM_PACKAGES.has(name)) return new Response(null, { status: 404 });
	const cacheKey = `ata:${url}`;
	const cached = await cacheGet<string>('dts', cacheKey);
	if (cached !== undefined) {
		return new Response(cached, { status: 200, headers: { 'content-type': 'application/octet-stream' } });
	}
	if (!live()) return new Response(null, { status: 404 });
	const response = await fetch(input, init);
	if (response.ok) {
		const text = await response.clone().text();
		void cachePut('dts', cacheKey, text);
	}
	return response;
}

// =============================================================================
// ENGINE
// =============================================================================

/**
 * Creates the session's acquisition engine. The toolchain loads lazily on
 * the first enqueue; every failure degrades to a warning — types are an
 * upgrade, never a dependency.
 *
 * @param tsHandle - The session's TS setup handle (extraLib registration).
 * @param onProblem - Sink for user-facing acquisition problems.
 * @returns The engine.
 */
export function createAtaEngine(tsHandle: TypescriptSetupHandle, onProblem: (message: string) => void): AtaEngine {
	let disposed = false;
	let timer: ReturnType<typeof setTimeout> | null = null;
	/** file key -> latest source supplier (read when the debounce fires). */
	const pending = new Map<string, () => string>();
	/** The lazily loaded toolchain (null until first use; resolves null when it cannot load). */
	let toolchain: Promise<Toolchain | null> | null = null;
	/** Moved on by cancel(): work of an older generation requests and registers nothing more. */
	let generation = 0;
	/** The setup passes run on (null until the first pass, and after a cancel() that caught one running). */
	let acquirer: Acquirer | null = null;

	// step: load the toolchain — dynamic imports keep typescript and the ATA
	// engine out of the main bundle
	const loadToolchain = async (): Promise<Toolchain | null> => {
		try {
			const [tsModule, ataModule] = await Promise.all([import('typescript'), import('@typescript/ata')]);
			return { typescript: tsModule.default ?? (tsModule as unknown as typeof import('typescript')), setupTypeAcquisition: ataModule.setupTypeAcquisition };
		} catch (err) {
			onProblem(`[types] automatic type acquisition unavailable: ${err instanceof Error ? err.message : String(err)}`);
			return null;
		}
	};

	// step: one ATA setup for the current generation, whose fetches and files stop counting once cancel() moves past it
	const createAcquirer = (tools: Toolchain): Acquirer => {
		const owner = { generation, running: 0, requests: 0 };
		const live = (): boolean => !disposed && owner.generation === generation;
		const cappedFetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
			// step: a cancelled pass's further downloads answer as missing, with no request and nothing counted
			if (!live()) return Promise.resolve(new Response(null, { status: 404 }));
			owner.requests += 1;
			if (owner.requests <= ATA_MAX_REQUESTS) return cachedFetch(input, init, live);
			if (owner.requests === ATA_MAX_REQUESTS + 1) onProblem(`[types] stopped downloading types after ${ATA_MAX_REQUESTS} requests; some imports will have no types`);
			return Promise.resolve(new Response(null, { status: 404 }));
		};
		const acquire = tools.setupTypeAcquisition({
			projectName: 'rr-appdev',
			typescript: tools.typescript,
			fetcher: cappedFetch,
			delegate: {
				// step: every downloaded .d.ts registers at its real
				// node_modules path, through the session handle so the libs
				// dispose with the session; a cancelled pass's files do not
				receivedFile: (code: string, path: string) => {
					if (live()) tsHandle.addExtraLib(code, `file://${path}`);
				},
				errorMessage: (message: string) => {
					if (live()) onProblem(`[types] ${message}`);
				},
			},
		});
		return Object.assign(owner, { acquire });
	};

	// step: the debounce body — one pass over every pending file's current text
	const fire = async (): Promise<void> => {
		const batchGeneration = generation;
		const batch = [...pending.values()];
		pending.clear();
		toolchain ??= loadToolchain();
		const tools = await toolchain;
		// step: a cancel() while the toolchain loaded dropped this batch
		if (!tools || disposed || batchGeneration !== generation) return;
		acquirer ??= createAcquirer(tools);
		const current = acquirer;
		for (const getSource of batch) {
			current.running += 1;
			current.acquire(getSource()).then(
				() => {
					current.running -= 1;
				},
				(err: unknown) => {
					current.running -= 1;
					if (!disposed && current.generation === generation) onProblem(`[types] ${err instanceof Error ? err.message : String(err)}`);
				}
			);
		}
	};

	return {
		enqueue: (key: string, getSource: () => string) => {
			if (disposed) return;
			pending.set(key, getSource);
			if (timer) clearTimeout(timer);
			timer = setTimeout(() => {
				timer = null;
				void fire();
			}, ATA_DEBOUNCE_MS);
		},
		cancel: () => {
			generation += 1;
			if (timer) clearTimeout(timer);
			timer = null;
			pending.clear();
			// step: a setup with no pass running finished every download it started, so it serves the next pass.
			// One caught mid-pass keeps the packages it started marked as taken, and their downloads stop here, so
			// it would never fetch them again: the next pass starts on a new setup
			if (acquirer && acquirer.running === 0) acquirer.generation = generation;
			else acquirer = null;
		},
		dispose: () => {
			disposed = true;
			if (timer) clearTimeout(timer);
			timer = null;
			pending.clear();
		},
	};
}
