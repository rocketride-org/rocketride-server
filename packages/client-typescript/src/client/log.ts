/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Run-log API namespace for the RocketRide TypeScript SDK.
 *
 * Provides typed access to the per-task run-log continuum via the
 * `rrext_log` DAP command (dispatched by `subcommand`): chapters (tracks)
 * for the activity bar, ranged/paged event reads for replay, and log
 * deletion. The server (EaaS) is the ONE read path — it composes store
 * segments and local spool via the stream's control file; clients never
 * touch storage.
 */

import type { RocketRideClient } from './client.js';
import { LogEventStream } from './log-stream.js';
import type { LogChaptersResult, LogDeleteResult, LogReadParams, LogReadResult, LogSegmentParams, LogSegmentResult, LogStreamIdentity, LogStreamRef, LogStreamsResult } from './types/log.js';

function isPresent(value: unknown): boolean {
	return value !== undefined && value !== null && value !== '';
}

function streamArgs(stream: LogStreamRef): Record<string, unknown> {
	const args: Record<string, unknown> = {
		projectId: stream.projectId,
		source: stream.source,
	};
	if (isPresent(stream.owner)) args.owner = stream.owner;
	if (isPresent(stream.teamId)) args.teamId = stream.teamId;
	if (stream.runKind !== undefined && stream.runKind !== null) {
		args.runKind = stream.runKind;
	}
	if (stream.version !== undefined && stream.version !== null) {
		args.version = stream.version;
	}
	return args;
}

// =============================================================================
// LOG API CLASS
// =============================================================================

/**
 * Typed wrapper around the `rrext_log` DAP command and its subcommands.
 *
 * Accessed via `client.log` — not instantiated directly. All methods
 * delegate to {@link RocketRideClient.call} which handles envelope
 * unwrapping and error propagation.
 */
export class LogApi {
	/** @param client - The parent RocketRideClient that owns this namespace. */
	constructor(private client: RocketRideClient) {}

	// =========================================================================
	// RUN LOG
	// =========================================================================

	/**
	 * Opens a DVR session over one source continuum.
	 *
	 * The session is the replay/monitoring surface: position-based
	 * `seek`/`get*`/`play` over reconstructed events — storage layout
	 * (segments, keyframes, deltas) is invisible. Dispose with
	 * {@link LogEventStream.closeEventStream} when done.
	 *
	 * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
	 * @returns A new, unpositioned session (call `seek()` first).
	 */
	openEventStream(stream: LogStreamRef): LogEventStream {
		return new LogEventStream(this.client, stream);
	}

	/**
	 * Lists a stream's chapters (tracks) and activity-bar metadata.
	 *
	 * Everything the timeline needs from one small read: per-run begin/end
	 * times + starting seq + outcome, segment activity spans, the stream's
	 * retained window, and the retention horizon.
	 *
	 * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
	 * @returns Chapters, activity spans, and stream timeline metadata.
	 */
	async chapters(stream: LogStreamRef): Promise<LogChaptersResult> {
		return this.client.call<LogChaptersResult>('rrext_log', {
			subcommand: 'chapters',
			...streamArgs(stream),
		});
	}

	/**
	 * Lists the continua of one source in each scope you may read, each with its chapters.
	 *
	 * Covers your own dev stream, your own @me deploy stream, the deploy
	 * stream of each team you can monitor, and the organization's for an org
	 * admin. A pinned version's run (`:<version>`) logs into a continuum of
	 * its own: each scope lists its published version's continuum first,
	 * then each pinned version's, ascending, carrying `version` (pass it back
	 * on the stream reference to open that one). Never-logged streams are absent.
	 *
	 * @param identity - Source identity (projectId + source); the scopes come from your permissions.
	 * @returns One entry per readable stream: the `chapters()` body tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and `owner`, and `version` on a pinned version's.
	 */
	async streams(identity: LogStreamIdentity): Promise<LogStreamsResult> {
		return this.client.call<LogStreamsResult>('rrext_log', {
			subcommand: 'streams',
			projectId: identity.projectId,
			source: identity.source,
		});
	}

	/**
	 * Reads a seq/time range of events from the continuum, paged.
	 *
	 * Range forms: `fromSeq`/`toSeq`, `fromTime`/`toTime` (omit the upper
	 * bound for "to now"), or `fromTime` → `toSegment`. When the response
	 * carries `nextSeq`, pass it back as `cursor` to continue; a
	 * `truncatedAtSeq` flag means the request reached below the retention
	 * horizon.
	 *
	 * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
	 * @param params - Range, paging, and filter options.
	 * @returns The page of events plus paging/truncation metadata.
	 */
	async read(stream: LogStreamRef, params: LogReadParams = {}): Promise<LogReadResult> {
		const args: Record<string, unknown> = {
			subcommand: 'read',
			...streamArgs(stream),
		};
		if (params) {
			for (const key of ['fromSeq', 'toSeq', 'fromTime', 'toTime', 'toSegment', 'cursor', 'maxEvents', 'maxBytes', 'types'] as const) {
				const value = params[key];
				if (value !== undefined && value !== null) {
					args[key] = value;
				}
			}
		}
		return this.client.call<LogReadResult>('rrext_log', args);
	}

	/**
	 * Fetches one segment's raw JSONL bytes, chunked by byte offset.
	 *
	 * The bulk replay path: the server does no line scanning, filtering, or
	 * parsing — it hands over the immutable segment content in
	 * whole-line-aligned chunks (each response ends on a newline, so every
	 * chunk parses standalone). Repeat with the returned `nextOffset` until
	 * `final`. The active segment is served up to its current length; the
	 * live subscription covers growth past that. The segment table (ids +
	 * time extents) comes from {@link chapters}.
	 *
	 * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
	 * @param segment - Segment id within the stream.
	 * @param params - Byte offset to continue from + optional chunk ceiling.
	 * @returns One raw chunk plus paging metadata.
	 */
	async segment(stream: LogStreamRef, segment: number, params: LogSegmentParams = {}): Promise<LogSegmentResult> {
		const args: Record<string, unknown> = {
			subcommand: 'segment',
			...streamArgs(stream),
			segment,
		};
		if (params?.offset !== undefined && params.offset !== null) {
			args.offset = params.offset;
		}
		if (params?.maxBytes !== undefined && params.maxBytes !== null) {
			args.maxBytes = params.maxBytes;
		}
		return this.client.call<LogSegmentResult>('rrext_log', args);
	}

	/**
	 * Deletes log data for a stream (destructive).
	 *
	 * Provide `beforeTime` to drop segments wholly older than the cutoff
	 * (chapters trimmed, horizon advanced), or `all: true` to delete all sealed
	 * historical segments, clear the chapter list, and remove the control file
	 * (when no live writer is active, the next fresh run may restart `logSeq`
	 * from 1; an engine kept idle from before the delete goes on above the old
	 * numbers). Calling `delete(stream, { all: true })` during a live run removes
	 * historical sealed segments and clears the chapter list while the active
	 * writer retains `lastSeq`, continues writing its active segment, and
	 * recreates the control file so later runs continue above that sequence;
	 * terminate the live run before deletion to wipe the stream and let
	 * `logSeq` restart from 1.
	 *
	 * A delete that comes while the last storage write of a run whose stop
	 * timed out is still running is refused (`previous storage write is still
	 * in flight`) and deletes nothing; call it again once that write has
	 * returned.
	 *
	 * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
	 * @param options - Cutoff time and/or the delete-all flag.
	 * @returns The number of segments deleted.
	 */
	async delete(stream: LogStreamRef, options: { beforeTime?: number; all?: boolean }): Promise<LogDeleteResult> {
		const { beforeTime, all } = options;
		return this.client.call<LogDeleteResult>('rrext_log', {
			subcommand: 'delete',
			...streamArgs(stream),
			...(beforeTime !== undefined && beforeTime !== null && { beforeTime }),
			...(all !== undefined && all !== null && { all }),
		});
	}
}
