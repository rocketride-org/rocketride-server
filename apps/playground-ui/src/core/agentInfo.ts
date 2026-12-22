// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Reading one agent: the contract read for its sources (what each source's
 * service declares about it) and settings, and the pipe catalog for its
 * listing (name, tagline, icon, README, default source). Two reads the
 * client already has; nothing here starts an engine.
 */

import type { RocketRideClient } from 'shell';
import type { AgentInfo, AgentListing, AgentParameter } from './model';
import { nameFromAddress } from './friendly';
import { describeSources, pickSource } from './sources';

// =============================================================================
// TYPES
// =============================================================================

/** One pipe catalog row, as `rrext_public_catalog {kind: 'pipe'}` returns it. */
interface CatalogRow {
	id?: string;
	name?: string;
	tagline?: string;
	description?: string;
	icon?: string;
	readme?: string;
	defaultSource?: string;
	publisher?: string;
}

/** One catalog page. */
interface CatalogPage {
	apps?: CatalogRow[];
}

// =============================================================================
// CACHES
// =============================================================================

/** Listings already found, by pipe address. */
const listings = new Map<string, AgentListing | null>();

// =============================================================================
// READS
// =============================================================================

/**
 * A catalog row as a listing.
 *
 * @param row - The row.
 * @param pipe - The pipe address (the name's fallback).
 * @returns The listing.
 */
function listingOf(row: CatalogRow, pipe: string): AgentListing {
	return {
		name: row.name || nameFromAddress(pipe),
		tagline: row.tagline || row.description || undefined,
		icon: row.icon || undefined,
		readme: row.readme || undefined,
		defaultSource: row.defaultSource || undefined,
		publisher: row.publisher || undefined,
	};
}

/**
 * An agent's listing: the caller's own-org publications first, then a store
 * search by its pipeline id. Null for an unlisted agent (a Play run, or a
 * version whose store block is not listed).
 *
 * @param client - The realm's client.
 * @param pipe - The pipe address (`developerId.pipelineId`).
 * @returns The listing, or null.
 */
export async function findListing(client: RocketRideClient, pipe: string): Promise<AgentListing | null> {
	if (listings.has(pipe)) return listings.get(pipe) ?? null;

	// step: the caller's own organization's publications
	const own = await client.call<CatalogPage>('rrext_public_catalog', { kind: 'pipe', offset: 0, limit: 100 });
	let row = own?.apps?.find((r) => r.id === pipe);

	// step: else the store, searched by the pipeline id
	if (!row) {
		const pipeId = pipe.split('.')[1];
		if (pipeId) {
			const found = await client.call<CatalogPage>('rrext_public_catalog', { kind: 'pipe', search: pipeId, offset: 0, limit: 20 });
			row = found?.apps?.find((r) => r.id === pipe);
		}
	}

	const listing = row ? listingOf(row, pipe) : null;
	listings.set(pipe, listing);
	return listing;
}

/**
 * Everything the Playground needs about one agent.
 *
 * @param client - The realm's client.
 * @param address - The address the agent was opened with (bare or naming a source).
 * @returns The agent.
 */
export async function loadAgent(client: RocketRideClient, address: string): Promise<AgentInfo> {
	// step: the contract read resolves the address for this caller
	const answer = await client.interfaces(address);

	// step: the listing (a failed read never hides the agent)
	const listing = await findListing(client, answer.address).catch(() => null);

	// step: the name is the pipeline's own (`name` in its file, as an app's
	// manifest names the app) for the version that answers; the listing's,
	// then the address, only when it has none
	const ownName = answer.name?.trim();
	const sources = describeSources(answer.sources);
	return {
		pipe: answer.address,
		listing: listing ? { ...listing, ...(ownName ? { name: ownName } : {}) } : { name: ownName || nameFromAddress(answer.address) },
		rung: answer.rung,
		version: answer.version,
		// An older server sends the team's id and no handle
		team: (answer as { handle?: string }).handle || answer.teamId,
		sources,
		source: pickSource(sources, address, listing?.defaultSource),
		parameters: (answer.parameters ?? []) as AgentParameter[],
	};
}

// =============================================================================
// FACTS
// =============================================================================

/**
 * The developer line the header shows in Advanced: publisher, then the person's own sent run, or the
 * publication's version (when the answer has one) and the rung and team it answered on.
 * A sent run is on `me` with no version. A run on any other rung is a publication's, and its live
 * control may answer with no version, so the rung is shown whenever the run is not a sent one.
 * A team is shown by the name the server gives this reader (`@Development`).
 *
 * @param agent - The agent.
 * @returns The line.
 */
export function factsLine(agent: Pick<AgentInfo, 'pipe' | 'listing' | 'rung' | 'version' | 'team'>): string {
	const parts = [agent.listing.publisher ?? agent.pipe.split('.')[0]];
	if (agent.rung === 'me' && agent.version === null) {
		parts.push('your Play run');
		return parts.join(' · ');
	}
	if (agent.version !== null) parts.push(`v${agent.version}`);
	parts.push(agent.rung === 'team' && agent.team ? agent.team : agent.rung);
	return parts.join(' · ');
}
