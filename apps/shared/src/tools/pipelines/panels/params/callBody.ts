// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The HTTP call example's body, from what the source accepts.
 *
 * The data door delivers a request body on the lane its Content-Type
 * selects (`application/json` on `json`, `text/*` on `text`,
 * `application/rocketride-question` on `questions`, `image/*`, `audio/*`,
 * `video/*` on their lanes, anything else on the raw `tags` lane), and a
 * body sent on a lane nothing reads is answered 200 OK while reaching no
 * component. So the example's body is not a choice: it is derived from the
 * lanes the source accepts.
 *
 * What a source accepts is the lanes its service declares on `_source` (the
 * catalog's `lanes`, the same list `interfaces()` reports per source),
 * narrowed to the ones a component of the pipeline reads from it when that
 * is known (the spec's `input` connections from the source, or the running
 * endpoint's own `lanes` note); a webhook declares seven lanes, and a
 * pipeline that wires only `json` takes only a JSON body. A wiring that reads
 * none of the declared lanes does not narrow anything: the declaration
 * stands, so the example still shows the first declared lane's body, though
 * a body on it reaches no component of that pipeline.
 *
 * Where a source accepts several, the example sends the FIRST in this
 * stable order, and says which: JSON, text, a question, a file upload, an
 * image, audio, video. JSON leads as the richest body; the file kinds come
 * last because a file upload reaches a typed lane only by its own type. A
 * source that accepts none of these (it declares no lanes, or only lanes no
 * body reaches) keeps the raw-bytes body.
 *
 * Pure; unit-tested under node:test.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The body kinds the HTTP example can show. */
export type CallBodyKind = 'json' | 'text' | 'question' | 'file' | 'binary';

/** One body the HTTP example sends. */
export interface ICallBody {
	/** What kind of body it is. */
	kind: CallBodyKind;
	/** The lane it is delivered on ('' for raw bytes on no declared lane). */
	lane: string;
	/** The request's Content-Type header. */
	contentType: string;
	/** The request body's text, as the example prints it. */
	body: string;
	/** The file a multipart body uploads: what an SDK call sends as bytes of that type. */
	file?: { name: string; contentType: string };
	/** Which body this is and why, in one sentence. */
	note: string;
}

/** One lane a body reaches, in the order the examples prefer them. */
interface ILaneBody {
	lane: string;
	kind: CallBodyKind;
	/** The words naming what the lane takes ("JSON", "files"). */
	words: string;
	/** The words naming what the example sends on it ("a JSON body", "a file upload"). */
	sends: string;
	contentType: string;
	body: string;
	file?: { name: string; contentType: string };
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The multipart boundary the file examples use. */
const BOUNDARY = 'rocketride';

/**
 * A multipart file upload's body, one file part.
 *
 * @param filename - The example file's name.
 * @param contentType - The file part's own type, which picks its lane.
 * @returns The body text.
 */
function fileUpload(filename: string, contentType: string): string {
	return [`--${BOUNDARY}`, `Content-Disposition: form-data; name="file"; filename="${filename}"`, `Content-Type: ${contentType}`, '', '<file bytes>', `--${BOUNDARY}--`].join('\n');
}

/** The lanes a request body reaches, in the stable order the examples prefer them. */
const LANE_BODIES: readonly ILaneBody[] = [
	{ lane: 'json', kind: 'json', words: 'JSON', sends: 'a JSON body', contentType: 'application/json', body: '{"message": "Hello from RocketRide"}' },
	{ lane: 'text', kind: 'text', words: 'text', sends: 'a text body', contentType: 'text/plain; charset=utf-8', body: 'Hello from RocketRide' },
	{ lane: 'questions', kind: 'question', words: 'a question', sends: 'a question', contentType: 'application/rocketride-question', body: '{"questions": [{"text": "What is in this document?"}]}' },
	{ lane: 'tags', kind: 'file', words: 'files', sends: 'a file upload', contentType: `multipart/form-data; boundary=${BOUNDARY}`, body: fileUpload('document.pdf', 'application/pdf'), file: { name: 'document.pdf', contentType: 'application/pdf' } },
	{ lane: 'image', kind: 'file', words: 'images', sends: 'an image upload', contentType: `multipart/form-data; boundary=${BOUNDARY}`, body: fileUpload('image.png', 'image/png'), file: { name: 'image.png', contentType: 'image/png' } },
	{ lane: 'audio', kind: 'file', words: 'audio', sends: 'an audio upload', contentType: `multipart/form-data; boundary=${BOUNDARY}`, body: fileUpload('audio.mp3', 'audio/mpeg'), file: { name: 'audio.mp3', contentType: 'audio/mpeg' } },
	{ lane: 'video', kind: 'file', words: 'video', sends: 'a video upload', contentType: `multipart/form-data; boundary=${BOUNDARY}`, body: fileUpload('video.mp4', 'video/mp4'), file: { name: 'video.mp4', contentType: 'video/mp4' } },
];

/** The body of a source whose lanes no body reaches: raw bytes, as before. */
const RAW_BODY = { kind: 'binary' as const, lane: '', contentType: 'application/octet-stream', body: '<binary request body>' };

// =============================================================================
// THE LANES A SOURCE ACCEPTS
// =============================================================================

/**
 * The lanes a source's service declares on `_source`, in its order.
 *
 * @param service - The source's catalog entry (summary or full definition), or undefined.
 * @returns The lane names; empty when unknown or none are declared.
 */
export function declaredSourceLanes(service: unknown): string[] {
	// Step 1: the service's lane map, when it has one
	const lanes = typeof service === 'object' && service !== null ? (service as { lanes?: unknown }).lanes : undefined;
	const declared = typeof lanes === 'object' && lanes !== null ? (lanes as Record<string, unknown>)._source : undefined;

	// Step 2: its `_source` entries that are lane names
	return Array.isArray(declared) ? declared.filter((lane): lane is string => typeof lane === 'string' && lane !== '') : [];
}

/**
 * The lanes the pipeline's components read from one source: the spec's
 * `input` connections whose `from` is the source, in first-seen order.
 *
 * @param sourceId - The source component's id.
 * @param components - The pipeline's components (their `input` connections).
 * @returns The lane names; empty when nothing reads from the source.
 */
export function wiredSourceLanes(sourceId: string, components: ReadonlyArray<{ input?: ReadonlyArray<{ lane?: unknown; from?: unknown }> | null } | null | undefined>): string[] {
	// Step 1: every connection out of the source, by its lane, each once
	const lanes: string[] = [];
	for (const component of components) {
		for (const connection of component?.input ?? []) {
			if (connection?.from === sourceId && typeof connection.lane === 'string' && connection.lane && !lanes.includes(connection.lane)) lanes.push(connection.lane);
		}
	}
	return lanes;
}

/**
 * The lanes a source accepts: the declared ones narrowed to those a
 * component reads, when the reads are known and meet the declaration.
 * Otherwise the declaration when there is one, even when reads are known
 * and meet none of it (a wiring that does not match the declaration: the
 * example then shows a declared lane's body, which reaches no component),
 * and the reads when nothing is declared.
 *
 * @param declared - The lanes the source's service declares.
 * @param read - The lanes a component reads from it (the wiring, or the running endpoint's note).
 * @returns The accepted lanes, in the declaration's order when there is one.
 */
export function acceptedLanes(declared: readonly string[] | undefined, read: readonly string[] | undefined): string[] {
	// Step 1: with both known, the declared lanes something reads
	const ofService = declared ?? [];
	const readLanes = read ?? [];
	const both = ofService.filter((lane) => readLanes.includes(lane));
	if (both.length > 0) return both;

	// Step 2: otherwise the declaration, else what is read
	return ofService.length > 0 ? [...ofService] : [...readLanes];
}

/**
 * The lanes one source of a pipeline accepts: its service's declaration,
 * narrowed by the pipeline's wiring.
 *
 * @param service - The source's catalog entry, or undefined.
 * @param sourceId - The source component's id.
 * @param components - The pipeline's components.
 * @returns The accepted lanes.
 */
export function sourceInputLanes(service: unknown, sourceId: string, components: Parameters<typeof wiredSourceLanes>[1]): string[] {
	return acceptedLanes(declaredSourceLanes(service), wiredSourceLanes(sourceId, components));
}

/** The pipeline facts the pipe address's source is found from. */
export interface IPipeSpec {
	/** The default source's component id, when the pipeline names one. */
	source?: string;
	/** The components: id, provider, the author's source mark and the input wiring. */
	components?: ReadonlyArray<{ id?: string; provider?: string; config?: Record<string, unknown>; input?: ReadonlyArray<{ lane?: unknown; from?: unknown }> | null } | null | undefined>;
}

/**
 * The lanes the source a two-segment address (`developerId.pipeId`) reaches
 * accepts: the pipeline's default source, else its only source. A source is
 * a component whose service is a `source`, or that the author marked one
 * (`config.mode`), as the server decides it.
 *
 * @param pipeline - The pipeline spec.
 * @param services - The services catalog, keyed by provider.
 * @returns The accepted lanes, or undefined when the address reaches no
 *   single source (several sources and no default: callers must name one).
 */
export function pipeAddressLanes(pipeline: IPipeSpec, services: Record<string, unknown> | undefined): string[] | undefined {
	// Step 1: the components that are sources, by the server's rule
	const components = (pipeline.components ?? []).filter((c): c is NonNullable<typeof c> => !!c && typeof c.id === 'string');
	const isSource = (c: (typeof components)[number]): boolean => {
		const classType = (services?.[c.provider ?? ''] as { classType?: unknown } | undefined)?.classType;
		return (Array.isArray(classType) && classType.includes('source')) || c.config?.mode === 'Source';
	};
	const sources = components.filter(isSource);

	// Step 2: the default source the pipeline names, else its only one
	const target = (pipeline.source ? components.find((c) => c.id === pipeline.source) : undefined) ?? (sources.length === 1 ? sources[0] : undefined);
	if (!target?.id) return undefined;

	// Step 3: what that source accepts, narrowed by the wiring
	return sourceInputLanes(services?.[target.provider ?? ''], target.id, components);
}

// =============================================================================
// THE BODY
// =============================================================================

/**
 * A list of words as a sentence fragment: "JSON", "JSON and text",
 * "JSON, text and files".
 *
 * @param words - The words, in order.
 * @returns The fragment.
 */
function listWords(words: readonly string[]): string {
	if (words.length <= 1) return words.join('');
	return `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
}

/**
 * The HTTP example's body for the lanes a source accepts.
 *
 * @param lanes - The accepted lanes (see {@link acceptedLanes}); undefined when unknown.
 * @returns The body: the first accepted lane in the stable order, with a note saying which and why.
 */
export function callBodyOf(lanes: readonly string[] | undefined): ICallBody {
	// Step 1: the bodies the source accepts, in the stable order
	const accepted = LANE_BODIES.filter((entry) => lanes?.includes(entry.lane));

	// Step 2: none (lanes unknown, none declared, or only lanes no body reaches): raw bytes, saying why
	if (accepted.length === 0) {
		const note = !lanes ? "The source's input lanes are not known here, so the example sends raw bytes." : lanes.length > 0 ? `This source's lanes (${lanes.join(', ')}) take no HTTP body type of their own, so the example sends raw bytes.` : 'This source declares no input lanes, so the example sends raw bytes.';
		return { ...RAW_BODY, note };
	}

	// Step 3: the first one, and which of several it is
	const [first] = accepted;
	const words = accepted.map((entry) => entry.words).filter((word, index, all) => all.indexOf(word) === index);
	const note = words.length === 1 ? `This source accepts ${first.words}, so the example sends ${first.sends}.` : `This source accepts ${listWords(words)}; the example sends ${first.sends}, the first of them.`;
	return { kind: first.kind, lane: first.lane, contentType: first.contentType, body: first.body, ...(first.file ? { file: first.file } : {}), note };
}
