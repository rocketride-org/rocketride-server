// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Feeds: the sources of a connection's pipeline that a file can be uploaded
 * through, as the server reports them. A source that is wired to nothing takes
 * a file like any other and stores it nowhere, so one is only offered when the
 * server says that it feeds the store.
 */

import type { PipeSource } from 'rocketride';
import type { ExplorerClient } from 'shared/explorer';
import type { SavedVectorConnection } from './savedConnections';

/** A source as `interfaces()` describes it. A server from before the field sends no `stores`. */
type DescribedSource = PipeSource & { stores?: Array<{ nodeId: string; lanes: string[] }> };

/** A source whose files end up in the store. */
export interface FeedingSource {
	nodeId: string;
	/** Its name, with its id when another one has the same. */
	name: string;
	/** What a file is sent to. */
	address: string;
	/** The ids of all the stores its files go to, this one and any other. */
	stores: string[];
}

/** The sources that feed a store, or why they are not known. */
export type Feeds = { sources: FeedingSource[] } | { unknown: string };

/** The lane any file can enter a pipeline on: its parser reads it. */
const ANY_FILE = 'tags';

/** The lane on which a vector store takes what it is to keep. */
const TO_KEEP = 'documents';

/** The lane on which a store is only searched. A store of files keeps what comes on any other. */
const TO_SEARCH = 'questions';

/**
 * Reads which sources feed a connection's store.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The sources, none when no source does, or a sentence when the
 *          server does not say or could not be asked; never throws.
 */
export async function readFeeds(client: Pick<ExplorerClient, 'interfaces'>, conn: SavedVectorConnection): Promise<Feeds> {
	let described: Record<string, DescribedSource> | undefined;
	try {
		described = (await client.interfaces(conn.address)).sources;
	} catch (err) {
		return { unknown: `Files cannot be uploaded from here now: the sources of this pipeline could not be read. ${err instanceof Error ? err.message : String(err)}` };
	}
	const open = Object.values(described ?? {}).filter((source) => source.kind === 'request' && source.entry === 'data' && source.lanes.includes(ANY_FILE));
	const feeding = open.filter((source) => source.stores?.some((store) => store.nodeId === conn.storeNodeId && store.lanes.includes(TO_KEEP)));
	if (feeding.length === 0 && (!described || open.some((source) => !source.stores))) {
		return { unknown: 'Files cannot be uploaded from here: this server does not say which source of the pipeline feeds the store.' };
	}
	const shared = (name: string): boolean => feeding.filter((source) => source.name === name).length > 1;
	return {
		// At the address the connection's tool calls are made on, so both reach the same publication.
		sources: feeding.map(({ nodeId, name, stores }) => ({
			nodeId,
			name: shared(name) ? `${name} (${nodeId})` : name,
			address: `${conn.address}.${nodeId}`,
			stores: stores!.filter((store) => store.lanes.some((lane) => lane !== TO_SEARCH)).map((store) => store.nodeId),
		})),
	};
}
