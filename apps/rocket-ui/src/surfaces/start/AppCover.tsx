// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * An app's card on the shelf: the picture taken of it while it last ran (appPicture.ts), or until there is one a
 * cover: a small screen of an app of its kind, in its own accent, with the mascot in it (covers/drawings.tsx). The
 * kind is the one recorded with the app (coverChoice.ts), else what its files say it is.
 */

import React, { useEffect, useState } from 'react';
import type { CoverKind } from 'shared/modules/agent/covers';
import { useAppPicture } from '../preview/appPicture';
import type { StoredApp } from '../preview/session/appStore';
import { getWorkspaceVfs } from '../workspace/vfs/workspace';
import { readCover } from './coverChoice';
import { DRAWINGS } from './covers/drawings';
import { Drawing } from './StartShelf';

// =============================================================================
// WHAT THE APP'S FILES SAY
// =============================================================================

/** What an app is. */
export type AppKind = CoverKind;

/** What a cover is drawn from. */
export interface CoverFacts {
	readonly kind: AppKind;
	/** Which of the kind's drawings; one it does not have, or none: the app's name picks. */
	readonly pose?: string;
	/** The app's own accent; undefined when its files name none. */
	readonly accent?: string;
}

/** A node in a pipeline. */
const PIPELINE = /"provider":\s*"/;

/** A node whose name starts with one of these; a pipeline may write it with or without the `rocketride.` before it. */
const node = (names: string): RegExp => new RegExp(`"provider":\\s*"(?:rocketride\\.)?(?:${names})`);

/**
 * The kinds an app's files can show, the first that fits, in this order. The other kinds are only ever recorded:
 * nothing in the files says them surely, and a word in the name is no sign.
 *
 * A canvas that moves may be a chart or a background, so a game also has to be steered with keys or keep a score.
 * Documents are read for most chats about them, so that alone makes an app one for files only when it is no chat.
 */
const KINDS: ReadonlyArray<readonly [AppKind, RegExp]> = [
	['game', /^(?=[\s\S]*<canvas)(?=[\s\S]*requestAnimationFrame)(?=[\s\S]*(?:Arrow(?:Left|Right)|\bKey[AD]\b|setScore|\bscore\s*\+[+=]|game ?over|(?:high|best) ?score))/i],
	['video', node('video_|frame_grabber"|twelvelabs"')],
	['image', node('image_generate_|background_removal"')],
	['audio', node('audio_|tts_|cloud_tts"')],
	['files', /type=['"]file['"]/],
	['chat', /<Chat[A-Z\s>]|role:\s*['"]user['"]/],
	['files', node('parse"|llamaparse"|landing_ai_parse"|reducto"|ocr"')],
	['figures', /<table[\s>]|<DataGrid|<\w*Chart[\s>]/],
	['pipeline', PIPELINE],
];

/**
 * The accent the files give the app. An app the agent makes names its main hue in degrees (`const H = 235`, its UI
 * guide); any other may set an accent, brand or primary colour in hex. Greys are no accent. Drawn at one lightness
 * for every app, so each cover reads on a light and on a dark card.
 */
function accentOf(source: string): string | undefined {
	const hue = /\bconst H\s*=\s*(\d{1,3})\b/.exec(source)?.[1];
	if (hue !== undefined) return `oklch(0.63 0.14 ${Number(hue) % 360})`;
	for (const [, hex] of source.matchAll(/--[\w-]*(?:accent|brand|primary)[\w-]*['"]?\s*:\s*['"]?#([0-9a-f]{6})\b/gi)) {
		const [r, g, b] = [0, 2, 4].map((at) => parseInt(hex!.slice(at, at + 2), 16)) as [number, number, number];
		const max = Math.max(r, g, b);
		const range = max - Math.min(r, g, b);
		if (range < 40) continue;
		const turn = max === r ? (g - b) / range + 6 : max === g ? (b - r) / range + 2 : (r - g) / range + 4;
		return `hsl(${Math.round((turn % 6) * 60)}, 60%, 52%)`;
	}
	return undefined;
}

/**
 * What an app's files say about its cover.
 *
 * @param source - The text of its source files, joined.
 * @param hasScreen - Whether any of them draws a screen; pipelines without one are an endpoint.
 */
export function coverFacts(source: string, hasScreen = true): CoverFacts {
	const kind = !hasScreen && PIPELINE.test(source) ? 'endpoint' : KINDS.find(([, sign]) => sign.test(source))?.[0];
	return { kind: kind ?? 'screen', accent: accentOf(source) };
}

/** The facts with the recorded cover (`kind` or `kind:pose`) in place of what the files say; as they are without one. */
export function withRecorded(facts: CoverFacts, recorded: string | undefined): CoverFacts {
	const [kind, pose] = recorded?.split(':') ?? [];
	return kind && Object.keys(DRAWINGS).includes(kind) ? { accent: facts.accent, kind: kind as AppKind, pose } : facts;
}

/** The most source files read for a cover. */
const MAX_SOURCES = 24;

async function readFacts(folder: string): Promise<CoverFacts> {
	const view = getWorkspaceVfs();
	const paths = view
		.listEntries()
		.filter((entry) => entry.type === 'file' && entry.path.startsWith(`apps/${folder}/`) && /\.(tsx|css|pipe)$/.test(entry.path) && !/\/(node_modules|dist|build)\//.test(entry.path))
		.map((entry) => entry.path)
		.sort()
		.slice(0, MAX_SOURCES);
	const texts = await view.readMany(paths);
	const source = paths.map((path) => (typeof texts[path] === 'string' ? texts[path] : JSON.stringify(texts[path] ?? ''))).join('\n');
	return coverFacts(source, paths.some((path) => path.endsWith('.tsx')));
}

// =============================================================================
// THE COVER
// =============================================================================

/** The accents of apps that name none: the theme's own chart colours, without its warm ones. */
const THEME_ACCENTS = ['--rr-chart-1', '--rr-chart-3', '--rr-chart-4', '--rr-chart-9', '--rr-chart-10', '--rr-chart-7'];

/** A number that is always the same for one text. */
function numberOf(text: string): number {
	let n = 2166136261;
	for (const char of text) n = Math.imul(n ^ char.codePointAt(0)!, 16777619) >>> 0;
	return n;
}

/** What each kind is called where the cover is read out. */
const KIND_NAMES: Readonly<Record<AppKind, string>> = {
	game: 'a game',
	chat: 'a chat',
	files: 'an app for files',
	figures: 'a dashboard',
	pipeline: 'a pipeline',
	endpoint: 'an endpoint',
	image: 'an image app',
	audio: 'an audio app',
	voice: 'a voice app',
	video: 'a video app',
	form: 'a form',
	search: 'a search app',
	calendar: 'a calendar',
	map: 'a map',
	tasks: 'a task board',
	shop: 'a shop',
	screen: 'an app',
};

/** The drawing of a kind: the pose asked for, else always the same one for one name. */
export function poseOf(kind: AppKind, pose: string | undefined, name: string): string {
	const poses = Object.keys(DRAWINGS[kind]);
	return pose !== undefined && poses.includes(pose) ? pose : poses[(numberOf(name) >>> 8) % poses.length]!;
}

/** The cover of an app that has no picture. */
export const AppCover: React.FC<{ app: StoredApp; facts: CoverFacts }> = ({ app, facts: { kind, pose, accent } }) => {
	const drawings: Readonly<Record<string, React.FC>> = DRAWINGS[kind];
	const Cover = drawings[poseOf(kind, pose, app.name)]!;
	return (
		<svg className="rr-mini rr-cover" viewBox="0 0 240 150" role="img" aria-label={`${app.name}, ${KIND_NAMES[kind]}`} style={{ color: accent ?? `var(${THEME_ACCENTS[numberOf(app.folder) % THEME_ACCENTS.length]})` }}>
			<g aria-hidden>
				<rect width="240" height="150" className="rr-cover-ground" />
				<Cover />
			</g>
		</svg>
	);
};

/** What an app's card shows. The empty drawing keeps the card's shape, so nothing moves when either arrives. */
export const AppPicture: React.FC<{ app: StoredApp }> = ({ app }) => {
	const picture = useAppPicture(app.folder);
	const [failed, setFailed] = useState(false);
	const [facts, setFacts] = useState<CoverFacts | null>(null);
	const covered = picture === null || failed;
	useEffect(() => {
		if (!covered) return undefined;
		let current = true;
		readFacts(app.folder)
			.catch((): CoverFacts => ({ kind: 'screen' }))
			.then((next) => {
				if (current) setFacts(next);
			});
		return () => {
			current = false;
		};
	}, [covered, app.folder]);
	// a newer picture gets its own try
	useEffect(() => setFailed(false), [picture]);
	if (covered && facts) return <AppCover app={app} facts={withRecorded(facts, readCover(app))} />;
	return (
		<>
			<Drawing>{null}</Drawing>
			{picture && !failed && <img className="rr-shelf-picture" src={picture} alt={`${app.name}, as it last looked`} onError={() => setFailed(true)} />}
		</>
	);
};
