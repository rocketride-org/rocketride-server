// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The shelf under the start screen's box: small screens of finished things, each with the full prompt that builds
 * it, beside the workspace's own apps in cards of the same shape (their pictures and covers: AppCover). The screens are drawings with real words in them,
 * in the theme's colours; only the pictures inside the poster screen and the dark block of a server's answer keep
 * their own in every theme.
 */

import React from 'react';
import { MEDIA_MODEL_NOUNS, mediaAmong, mediaReady, type MediaKind, type MediaOffer, type MediaSettings } from 'shared/modules/agent/model';
import { FOLD } from './startMotion';

// =============================================================================
// THE DRAWINGS
// =============================================================================

/** The ground of every drawing, a card's shape: 240 by 150. */
export const Drawing: React.FC<{ children: React.ReactNode }> = ({ children }) => (
	<svg className="rr-mini" viewBox="0 0 240 150" aria-hidden>
		{children}
	</svg>
);

/** The invoices in the drawing under the one that does not add up. */
const GOOD_INVOICES = [
	['Print shop', '15 Jan', '412.50'],
	['Courier', '20 Jan', '96.20'],
	['Office rent', '1 Feb', '2,300.00'],
] as const;

const InvoiceDrawing: React.FC = () => (
	<Drawing>
		<text className="rr-mini-title" x="12" y="21">
			Invoices
		</text>
		<rect className="rr-mini-fill" x="174" y="8" width="54" height="19" rx="4" />
		<text className="rr-mini-on rr-mini-bold" x="201" y="21" textAnchor="middle">
			Add files
		</text>
		<g className="rr-mini-dim">
			<text x="12" y="44">
				From
			</text>
			<text x="86" y="44">
				Due
			</text>
			<text x="166" y="44" textAnchor="end">
				Total
			</text>
			<text x="178" y="44">
				Lines
			</text>
		</g>
		<rect className="rr-mini-mark" x="5" y="50" width="230" height="31" rx="4" />
		<g className="rr-mini-bold">
			<text x="12" y="63">
				Paper supplier
			</text>
			<text x="86" y="63">
				12 Jan
			</text>
			<text x="166" y="63" textAnchor="end">
				1,284.00
			</text>
			<text x="178" y="63">
				36.00 over
			</text>
		</g>
		<text className="rr-mini-dim" x="12" y="75.500">
			Lines come to 1,248.00
		</text>
		{GOOD_INVOICES.map(([from, due, total], i) => (
			<g key={from} transform={`translate(0 ${i * 21})`}>
				<text x="12" y="96">
					{from}
				</text>
				<text x="86" y="96">
					{due}
				</text>
				<text x="166" y="96" textAnchor="end">
					{total}
				</text>
				<text className="rr-mini-dim" x="178" y="96">
					Add up
				</text>
				{i < 2 && <path className="rr-mini-line" d="M12 102.500H228" />}
			</g>
		))}
	</Drawing>
);

const EndpointDrawing: React.FC = () => (
	<Drawing>
		<g className="rr-mini-code">
			<text x="12" y="19">
				<tspan className="rr-mini-bold">POST</tspan> /webhook/you.mailSort.webhook_1
			</text>
			<path className="rr-mini-line" d="M0 28.500H240" />
			<text x="12" y="43">
				My kettle came without its lid.
			</text>
			<text x="12" y="55">
				Can you send one this week?
			</text>
			<rect y="65" width="240" height="85" fill="#141414" />
			<g fill="#ffffff">
				<text className="rr-mini-key" x="12" y="81">
					{'{ "answers": [{'}
				</text>
				<text className="rr-mini-value" x="22" y="95">
					<tspan className="rr-mini-key">{'"topic": '}</tspan>
					{'"missing part",'}
				</text>
				<text className="rr-mini-value" x="22" y="109">
					<tspan className="rr-mini-key">{'"urgent": '}</tspan>
					true,
				</text>
				<text className="rr-mini-value" x="22" y="123">
					<tspan className="rr-mini-key">{'"reply": '}</tspan>
					{'"A new lid is on its way"'}
				</text>
				<text className="rr-mini-key" x="12" y="138">
					{'}] }'}
				</text>
			</g>
		</g>
	</Drawing>
);

const ContractsDrawing: React.FC = () => (
	<Drawing>
		<rect className="rr-mini-side" width="76" height="150" />
		<text className="rr-mini-bold" x="11" y="21">
			Contracts
		</text>
		<rect className="rr-mini-ground" x="5" y="30" width="66" height="18" rx="4" />
		<text x="11" y="42.500">
			Lease.pdf
		</text>
		<text x="11" y="61">
			Annex.pdf
		</text>
		<text x="11" y="79">
			Rules.pdf
		</text>
		<text className="rr-mini-dim" x="11" y="136">
			Add a file
		</text>
		<rect className="rr-mini-fill" x="112" y="9" width="118" height="20" rx="8" />
		<text className="rr-mini-on" x="171" y="22.300" textAnchor="middle">
			When can I give notice?
		</text>
		<text x="87" y="46">
			After 1 July. It has to be in
		</text>
		<text x="87" y="58">
			writing, 60 days ahead.
		</text>
		<path className="rr-mini-quote" d="M88 69V107" />
		<text className="rr-mini-bold" x="95" y="77">
			Lease.pdf
		</text>
		<g className="rr-mini-dim">
			<text x="95" y="90">
				&quot;...sixty days written notice,
			</text>
			<text x="95" y="102.500">
				not before 1 July...&quot;
			</text>
		</g>
		<rect className="rr-mini-field" x="86.500" y="119.500" width="143" height="21" rx="5" />
		<text className="rr-mini-dim" x="94" y="133.300">
			Ask about your contracts
		</text>
	</Drawing>
);

/** The four posters: pictures, so their colours are their own and stay in every theme. */
const POSTERS: ReadonlyArray<{ ink: string; picture: React.ReactNode }> = [
	{
		ink: '#1d2230',
		picture: (
			<>
				<rect width="49" height="74" fill="#f6f5f1" />
				<circle cx="24.500" cy="36" r="14" fill="#f29bb4" />
				<path d="M0 48Q12 39 25 46T49 42V74H0Z" fill="#c9cfc4" />
				<path d="M36 55V41M36 44q-4-1-4-5q4 1 4 5M36 48q4-1 4-5q-4 1-4 5" stroke="#2c3230" fill="#2c3230" />
			</>
		),
	},
	{
		ink: '#ffffff',
		picture: (
			<>
				<rect width="49" height="74" fill="#1d2230" />
				<path d="M36 16a8 8 0 1 0 6 12a7 7 0 0 1-6-12Z" fill="#f6efe2" />
				<g fill="#f6efe2">
					<circle cx="8" cy="22" r=".8" />
					<circle cx="17" cy="27" r=".7" />
					<circle cx="11" cy="35" r=".7" />
				</g>
				<path d="M0 41Q24 54 49 39" fill="none" stroke="#f6efe2" strokeWidth=".6" />
				<g fill="#f29bb4">
					<circle cx="8" cy="45.500" r="2" />
					<circle cx="19" cy="48" r="2" />
					<circle cx="31" cy="47" r="2" />
					<circle cx="42" cy="43.300" r="2" />
				</g>
			</>
		),
	},
	{
		ink: '#1d2230',
		picture: (
			<>
				<rect width="49" height="74" fill="#f2bfcc" />
				<g fill="#ffffff">
					{[0, 60, 120, 180, 240, 300].map((turn) => (
						<ellipse key={turn} cx="25" cy="28" rx="4.500" ry="8.500" transform={`rotate(${turn} 25 37)`} />
					))}
				</g>
				<circle cx="25" cy="37" r="4.500" fill="#2c3230" />
			</>
		),
	},
	{
		ink: '#1d2230',
		picture: (
			<>
				<rect width="49" height="74" fill="#c9d6dc" />
				<path d="M0 55Q14 44 27 52T49 47V74H0Z" fill="#a9bdb0" />
				<path d="M20 47V27L34 23V43" fill="none" stroke="#2c3230" strokeWidth="2" />
				<ellipse cx="17" cy="47" rx="4" ry="3" fill="#2c3230" />
				<ellipse cx="31" cy="43" rx="4" ry="3" fill="#2c3230" />
			</>
		),
	},
];

const PosterDrawing: React.FC = () => (
	<Drawing>
		<rect className="rr-mini-field" x="10.500" y="9.500" width="169" height="20" rx="5" />
		<text x="18" y="23">
			Garden concert, 12 June, calm
		</text>
		<rect className="rr-mini-fill" x="186" y="9" width="44" height="21" rx="5" />
		<text className="rr-mini-on rr-mini-bold" x="208" y="23" textAnchor="middle">
			Draw
		</text>
		{POSTERS.map(({ ink, picture }, i) => (
			<svg key={i} x={10 + i * 57} y="40" width="49" height="74" viewBox="0 0 49 74">
				{picture}
				<g className="rr-mini-bold" style={{ fill: ink }}>
					<text x="5" y="12.500">
						Garden
					</text>
					<text x="5" y="69">
						12 June
					</text>
				</g>
			</svg>
		))}
		<rect className="rr-mini-picked" x="64.500" y="37.500" width="54" height="79" rx="3" />
		<text className="rr-mini-dim" x="10" y="137">
			Second one picked
		</text>
		<rect className="rr-mini-field" x="173.500" y="123.500" width="56" height="19" rx="4" />
		<text x="201.500" y="136.300" textAnchor="middle">
			Download
		</text>
	</Drawing>
);

// =============================================================================
// THE IDEAS
// =============================================================================

/** A finished thing on the shelf: what it is, and the prompt that builds it with nodes that ship with the engine. */
export interface StartIdea {
	readonly caption: string;
	readonly prompt: string;
	/** The kind of media the thing makes as it runs, so it needs a model of that kind turned on; absent: none. */
	readonly needs?: MediaKind;
	readonly Drawing: React.FC;
}

export const IDEAS: readonly StartIdea[] = [
	{
		caption: 'Catch invoices that do not add up',
		prompt: 'Build an app where I drop in invoice PDFs. Read who each one is from, the due date, the line items and the total. Check that the lines add up to the total, and put the ones that do not at the top with the difference.',
		Drawing: InvoiceDrawing,
	},
	{
		caption: 'Sort customer email by API',
		prompt: 'Make an endpoint I can post a customer email to. It should send back JSON with the topic, whether it is urgent, and a short draft reply. Give me an example call when it is ready.',
		Drawing: EndpointDrawing,
	},
	{
		caption: 'Ask your contracts a question',
		prompt: 'Build a chat over the contracts I upload. Answer only from those files, quote the passage under each answer with the name of the file, and say so when the answer is not in there.',
		Drawing: ContractsDrawing,
	},
	{
		caption: 'Draw a poster four ways',
		prompt: 'Build a poster tool. I type the event, the date and a mood, and it generates four different pictures with the title and date set on top. I pick one and download it as a PNG for printing.',
		needs: 'image',
		Drawing: PosterDrawing,
	},
];

/** The idea the box's text came from: its prompt, whole or changed, while one of its sentences still stands as written. */
export const ideaIn = (text: string): StartIdea | undefined => IDEAS.find((idea) => idea.prompt.match(/[^.]+\./g)?.some((sentence) => text.includes(sentence.trim())));

/** Whether the text is an idea's prompt word for word, so nothing of the person's own is lost with it. */
export const isIdea = (text: string): boolean => IDEAS.some((idea) => idea.prompt === text.trim());

/**
 * The kind of media model an idea needs and the person does not have on: none chosen for the kind, or one whose
 * connection cannot serve now.
 *
 * @param idea - The idea.
 * @param media - The media nodes as last read; undefined while they are not, when nothing is said to be missing.
 * @param settings - The person's media settings.
 */
export function missingMedia(idea: StartIdea | undefined, media: readonly MediaOffer[] | undefined, settings: MediaSettings): MediaKind | undefined {
	const kind = idea?.needs;
	if (!kind || !media) return undefined;
	const service = mediaAmong(media, kind, settings[kind])?.service;
	return media.some((offer) => offer.kind === kind && offer.service === service && mediaReady(offer)) ? undefined : kind;
}

/** What an idea's card and the prompt box say of a missing media model. */
export const needsText = (kind: MediaKind): string => `Needs ${MEDIA_MODEL_NOUNS[kind]}`;

// =============================================================================
// THE SHELF
// =============================================================================

/** How many places the shelf has: the workspace's apps first, ideas in what is left. */
export const SHELF_PLACES = 4;
/** Under this width four cards would be too small to read, so the shelf is one row that scrolls sideways. */
export const SHELF_MIN_WIDTH = 900;
/** The space between two cards. */
const SHELF_GAP = 18;

/** The shelf's element: dropAndDock puts its sideways scroll back in the copy it fades. */
export const SHELF = 'rr-shelf';
/** A card's button on the shelf. */
export const SHELF_ITEM = 'rr-shelf-item';

/** The two lists lie side by side on one grid, so their cards line up. Grid gaps only, never flex gap (Chrome 84 / Safari 14.1). */
export const SHELF_CSS = `
.${SHELF} { display: grid; grid-template-columns: repeat(${SHELF_PLACES}, minmax(0, 1fr)); gap: ${SHELF_GAP}px; }
.${SHELF} ul { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: ${SHELF_GAP}px; list-style: none; margin: 0; padding: 0; min-width: 0; }
.${SHELF} li { min-width: 0; transition: opacity ${FOLD}, visibility ${FOLD}; }
.${SHELF} li[data-hidden] { opacity: 0; visibility: hidden; }
.${SHELF} li[data-dim]:not(:hover):not(:focus-within) { opacity: 0.7; }
.${SHELF}.is-row { grid-template-columns: none; grid-auto-flow: column; grid-auto-columns: max-content; justify-content: start; margin: -6px -4px 0; padding: 6px 4px 8px; overflow-x: auto; overflow-y: hidden; scroll-snap-type: x proximity; scroll-padding: 4px; scrollbar-width: thin; }
.${SHELF}.is-row ul { grid-auto-columns: 240px; }
.${SHELF}.is-row li { scroll-snap-align: start; }
.${SHELF_ITEM} { display: block; width: 100%; margin: 0; padding: 0; border: 0; background: none; color: var(--rr-text-primary); font: inherit; text-align: left; cursor: pointer; outline: none; }
.${SHELF_ITEM}:disabled { cursor: default; opacity: 0.6; }
.rr-shelf-shot { position: relative; display: block; border-radius: 10px; overflow: hidden; background: var(--rr-bg-card); box-shadow: 0 0 0 1px var(--rr-border); transition: transform ${FOLD}; }
.rr-shelf-shot::after { content: ''; position: absolute; top: 0; right: 0; bottom: 0; left: 0; border-radius: 10px; box-shadow: inset 0 0 0 1px var(--rr-text-primary); opacity: 0; transition: opacity ${FOLD}; }
.rr-shelf-shot svg { display: block; }
.${SHELF_ITEM}:not(:disabled):hover .rr-shelf-shot, .${SHELF_ITEM}:focus-visible .rr-shelf-shot { transform: translateY(-4px); }
.${SHELF_ITEM}:not(:disabled):active .rr-shelf-shot { transform: translateY(-1px); }
.${SHELF_ITEM}:not(:disabled):hover .rr-shelf-shot::after, .${SHELF_ITEM}:focus-visible .rr-shelf-shot::after, .${SHELF_ITEM}[data-used] .rr-shelf-shot::after { opacity: 1; }
.${SHELF_ITEM}:focus-visible .rr-shelf-shot { outline: 2px solid var(--rr-border-focus); outline-offset: 1px; }
.rr-shelf-picture { position: absolute; top: 0; left: 0; width: 100%; height: 100%; object-fit: cover; object-position: 50% 0; }
.rr-shelf-name, .rr-shelf-text { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; line-height: 1.4; }
.rr-shelf-name { margin-top: 9px; font-size: 13px; font-weight: 600; }
.rr-shelf-text { font-size: 12px; color: var(--rr-text-secondary); }
.rr-mini { width: 100%; height: auto; }
.rr-mini text { font-family: inherit; font-size: 9.5px; letter-spacing: -0.1px; }
.rr-mini { fill: var(--rr-text-primary); }
.rr-mini .rr-mini-title { font-size: 12px; font-weight: 600; }
.rr-mini .rr-mini-bold { font-weight: 600; }
.rr-mini .rr-mini-dim { fill: var(--rr-text-secondary); }
.rr-mini .rr-mini-on { fill: var(--rr-bg-default); }
.rr-mini .rr-mini-mark { fill: var(--rr-bg-list-hover); }
.rr-mini .rr-mini-side { fill: var(--rr-bg-paper); }
.rr-mini .rr-mini-ground { fill: var(--rr-bg-card); }
.rr-mini .rr-mini-line { fill: none; stroke: var(--rr-border); }
.rr-mini .rr-mini-field { fill: none; stroke: var(--rr-border-input); }
.rr-mini .rr-mini-quote { fill: none; stroke: var(--rr-brand); stroke-width: 2; }
.rr-mini .rr-mini-picked { fill: none; stroke: var(--rr-text-primary); stroke-width: 1.5; }
.rr-mini .rr-mini-code text { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 9px; white-space: pre; }
.rr-mini .rr-mini-value { fill: #ffffff; }
.rr-mini .rr-mini-key { fill: #a5a5a3; }
@media (prefers-reduced-motion: reduce) {
	.${SHELF} li, .rr-shelf-shot, .rr-shelf-shot::after { transition: none; }
	.${SHELF} .rr-shelf-shot { transform: none !important; }
}
`;

/** One card's look: the picture, its name, and a second line when there is one. */
export const ShelfCard: React.FC<{ name: string; text?: string; children: React.ReactNode }> = ({ name, text, children }) => (
	<>
		<span className="rr-shelf-shot">{children}</span>
		<span className="rr-shelf-name">{name}</span>
		{text && <span className="rr-shelf-text">{text}</span>}
	</>
);
