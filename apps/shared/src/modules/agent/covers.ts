// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The covers an app's card can show while there is no picture of the app: the kinds, and the named drawings (poses)
 * of the kinds that have more than one. The choice is one word in the app's package.json, `appManifest.cover`,
 * written `kind` or `kind:pose`. The Builder agent writes it and the start shelf reads it; nothing else does.
 */

/** Each kind with its poses; an empty list means it has one drawing. */
export const COVERS = {
	game: ['hop', 'snake'],
	chat: ['answer', 'typing'],
	files: ['mark', 'stamp'],
	figures: ['bars', 'line'],
	pipeline: [],
	endpoint: [],
	image: ['paint', 'pick'],
	audio: [],
	voice: [],
	video: [],
	form: [],
	search: [],
	calendar: [],
	map: [],
	tasks: [],
	shop: [],
	screen: ['page', 'grid'],
} as const satisfies Readonly<Record<string, readonly string[]>>;

/** What an app is, for its cover. */
export type CoverKind = keyof typeof COVERS;

/**
 * A recorded cover as the card can use it.
 *
 * @param value - Whatever `appManifest.cover` or a tool call holds.
 * @returns `kind` or `kind:pose`; the kind alone when its pose is unknown; undefined when it names no kind.
 */
export function coverOf(value: unknown): string | undefined {
	if (typeof value !== 'string') return undefined;
	const [kind = '', pose = ''] = value.trim().toLowerCase().split(':');
	// step: not Object.hasOwn, which the oldest browsers the start shelf serves do not have
	if (!Object.prototype.hasOwnProperty.call(COVERS, kind)) return undefined;
	const poses: readonly string[] = COVERS[kind as CoverKind];
	return poses.includes(pose) ? `${kind}:${pose}` : kind;
}
