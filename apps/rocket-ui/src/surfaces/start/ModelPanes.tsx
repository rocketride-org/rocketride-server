// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's drawing of the shared model panel (ModelPanel's `layout`): two panes. On the left the four
 * kinds, each with what it uses now; on the right the shown kind's providers, the open one with its models or what
 * it needs under it. Everything chosen here is the panel's own step (PanelView); this file only draws and moves.
 *
 * The panes keep one height and each list scrolls in its own, so nothing under the tray moves with the kind.
 */

import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { AlertCircle, TriangleAlert } from 'lucide-react';
import { commonStyles, ConnectionManager } from 'shell';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { Icon, registerServiceIcons, type ServiceIconsSource } from 'shared/tools/pipelines/panels/design/canvas/util/Icon';
import { mayMoveFocus, type EntryState, type ModelKind, type PanelEntry, type PanelView } from 'shared/tools/agent/ModelPanel';
import { FIRST } from 'shared/tools/agent/ProviderKeyRow';
import { FOLD, FOLD_MS, Fold } from './startMotion';

// =============================================================================
// TEXT
// =============================================================================

/** The provider Builder's agent is tested on most, marked in the list. */
const RECOMMENDED_SERVICE = 'rocketride.llm_anthropic';

/** The mark beside it. */
const RECOMMENDED_TEXT = 'Recommended';

/** The link to the Connections page. */
const MANAGE_TEXT = 'Manage connections';

/** The key field's line until something else is to be said. */
const KEY_KEPT_TEXT = 'Kept encrypted and never shown again.';

/** What a provider's row says at its right. */
const STATE_TEXT: Readonly<Record<EntryState, string>> = { ready: 'Connected', key: 'Add key', fix: 'Open connection', add: 'Add connection', stuck: 'Not available' };

/** The row that turns a media kind off. */
const OFF_TEXT: Readonly<Record<ModelKind, string>> = { coding: '', image: 'No images', audio: 'No audio', video: 'No video' };

// =============================================================================
// STYLES
// =============================================================================

/** The kinds' rows: how tall each is, the space between them, and the mark's step from one to the next. */
const KIND_HEIGHT = 56;
const KIND_GAP = 2;

const CSS = `
.rr-panes { display: grid; grid-template-columns: 216px minmax(0, 1fr); height: 308px; border: solid var(--rr-border); border-width: 1px 0; font-size: 13px; line-height: 1.45; color: var(--rr-text-primary); text-align: left; }
.rr-panes button { margin: 0; border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.rr-panes button[aria-disabled="true"] { cursor: default; }
.rr-panes :focus { outline: none; }
.rr-panes :focus-visible { outline: 2px solid var(--rr-border-focus); outline-offset: -2px; }
.rr-panes-left { display: flex; flex-direction: column; min-width: 0; box-sizing: border-box; padding: 8px; background: var(--rr-bg-panel); border-right: 1px solid var(--rr-border); }
.rr-panes-kinds { position: relative; display: grid; grid-auto-rows: ${KIND_HEIGHT}px; row-gap: ${KIND_GAP}px; }
.rr-panes-mark { position: absolute; left: 0; top: 0; width: 100%; height: ${KIND_HEIGHT}px; border-radius: 8px; background: var(--rr-text-primary); opacity: .08; transition: transform 220ms cubic-bezier(.2,.8,.2,1); }
.rr-panes .rr-panes-kind { position: relative; display: block; min-width: 0; padding: 8px 10px; border-radius: 8px; }
.rr-panes-name { display: flex; justify-content: space-between; align-items: baseline; font-weight: 500; color: var(--rr-text-secondary); transition: color ${FOLD}; }
[aria-selected="true"] > .rr-panes-name { font-weight: 600; color: var(--rr-text-primary); }
.rr-panes-word { margin-left: 4px; font-size: 12px; font-weight: 400; color: var(--rr-text-primary); opacity: 0; transition: opacity 200ms; }
.rr-panes-value { display: flex; align-items: center; min-width: 0; font-size: 12px; color: var(--rr-text-caption); transition: color ${FOLD}; }
.rr-panes-cut { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rr-panes-tick { flex: none; display: inline-flex; width: 0; height: 14px; overflow: hidden; opacity: 0; transition: width 200ms cubic-bezier(.2,.8,.2,1), opacity 200ms; }
.rr-panes-tick svg, .rr-panes-slot svg { flex: none; display: block; }
.rr-panes-warn { flex: none; margin-right: 5px; }
[data-saved] > .rr-panes-value { color: var(--rr-text-primary); }
[data-saved] .rr-panes-tick { width: 18px; opacity: 1; }
[data-saved] .rr-panes-tick path { stroke-dasharray: 1; animation: rr-panes-draw 240ms cubic-bezier(.2,.8,.2,1) 80ms both; }
[data-saved] .rr-panes-word { opacity: 1; }
@keyframes rr-panes-draw { from { stroke-dashoffset: 1; } to { stroke-dashoffset: 0; } }
.rr-panes .rr-panes-manage { margin-top: auto; padding: 7px 10px; border-radius: 8px; font-size: 12px; color: var(--rr-text-caption); }
.rr-panes .rr-panes-manage:hover { color: var(--rr-text-primary); }
.rr-panes-right { position: relative; min-width: 0; overflow: hidden; }
.rr-panes-layer { position: absolute; top: 0; right: 0; bottom: 0; left: 0; box-sizing: border-box; padding: 8px; overflow-x: hidden; overflow-y: auto; scrollbar-width: thin; scrollbar-color: var(--rr-border-hover) transparent; }
.rr-panes-layer[data-move="in"] { animation: rr-panes-in 200ms cubic-bezier(.2,.8,.2,1); }
.rr-panes-layer[data-move="out"] { opacity: 0; pointer-events: none; animation: rr-panes-out 160ms cubic-bezier(.2,.8,.2,1); }
@keyframes rr-panes-in { from { opacity: 0; transform: translateY(6px); } }
@keyframes rr-panes-out { from { opacity: 1; } }
.rr-panes .rr-panes-row { display: flex; align-items: center; box-sizing: border-box; width: 100%; min-height: 36px; padding: 0 10px; border-radius: 8px; }
.rr-panes-logo { flex: none; display: flex; margin-right: 10px; }
.rr-panes-title { flex: none; max-width: 65%; font-weight: 500; }
[aria-expanded="true"] > .rr-panes-title, [aria-pressed="true"] > .rr-panes-title { font-weight: 600; }
.rr-panes-using { flex: 1; margin-left: 10px; font-size: 12px; color: var(--rr-text-caption); }
.rr-panes-rec { flex: none; margin-left: 8px; font-size: 12px; color: var(--rr-text-caption); }
.rr-panes-state { flex: none; display: inline-flex; align-items: center; margin-left: 10px; font-size: 12px; color: var(--rr-text-caption); }
.rr-panes-state[data-todo] { color: var(--rr-text-primary); }
.rr-panes-state svg { margin-right: 6px; }
.rr-panes .rr-panes-model { min-height: 32px; color: var(--rr-text-secondary); transition: color ${FOLD}; }
.rr-panes .rr-panes-model[aria-checked="true"] { font-weight: 500; color: var(--rr-text-primary); }
.rr-panes-slot { flex: none; width: 26px; height: 14px; }
.rr-panes-slot path { stroke-dasharray: 1; stroke-dashoffset: 1; opacity: 0; transition: stroke-dashoffset 240ms cubic-bezier(.2,.8,.2,1); }
[aria-checked="true"] > .rr-panes-slot path { stroke-dashoffset: 0; opacity: 1; }
.rr-panes-needs { padding: 4px 10px 12px; }
.rr-panes-key form { align-items: center; }
.rr-panes-key form button { min-width: 100px; border-color: var(--rr-text-primary) !important; background: var(--rr-text-primary) !important; color: var(--rr-bg-default) !important; }
.rr-panes-line { display: flex; align-items: flex-start; margin: 8px 0 0; font-size: 12px; color: var(--rr-text-caption); }
.rr-panes-line[data-lead] { margin: 0 0 10px; color: var(--rr-text-secondary); }
.rr-panes-line[data-strong] { color: var(--rr-text-primary); }
.rr-panes-line > svg { flex: none; margin: 2px 6px 0 0; }
.rr-panes-line > span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.rr-panes-line > button { flex: none; margin-left: 8px; }
.rr-panes[data-narrow] { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); height: 392px; }
[data-narrow] > .rr-panes-left { padding: 6px; border-right: 0; border-bottom: 1px solid var(--rr-border); }
[data-narrow] .rr-panes-kinds { grid-template-columns: repeat(4, minmax(0, 1fr)); column-gap: ${KIND_GAP}px; }
[data-narrow] .rr-panes-mark { width: calc((100% - ${3 * KIND_GAP}px) / 4); }
.rr-panes[data-narrow] .rr-panes-kind { padding: 8px; }
[data-narrow] .rr-panes-word { display: none; }
[data-narrow] .rr-panes-tick { position: absolute; top: 10px; right: 6px; }
[data-narrow] .rr-panes-layer { padding: 6px; }
.rr-panes[data-narrow] .rr-panes-manage { width: 100%; margin-top: 6px; }
@media (hover: hover) {
	.rr-panes .rr-panes-kind[aria-selected="false"]:not([aria-disabled="true"]):hover, .rr-panes .rr-panes-row:not([aria-disabled="true"]):hover, .rr-panes .rr-panes-manage:hover { background: var(--rr-bg-toolbar-hover); }
}
@media (prefers-reduced-motion: reduce) {
	.rr-panes *, .rr-panes-layer[data-move] { animation: none !important; transition: none !important; }
}
`;

// =============================================================================
// PARTS
// =============================================================================

/** The check, whose stroke draws in. */
const Tick: React.FC = () => (
	<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
		<path pathLength={1} d="M2.8 7.4L5.7 10.3L11.2 4" />
	</svg>
);

/** The icon table last registered, so a tray that opens again parses nothing. */
let registered: ServiceIconsSource['icons'];

/** Keeps the node icons (the canvas's registry) as the services have them, and draws again when they load. */
function useNodeIcons(): void {
	const [, redraw] = useState(registered);
	useLayoutEffect(() => {
		const manager = ConnectionManager.getInstance();
		const take = ({ services, icons }: { services: Record<string, unknown>; icons?: Record<string, string> }): void => {
			if (!icons || Object.keys(icons).length === 0) return;
			if (icons !== registered) registerServiceIcons({ services: services as ServiceIconsSource['services'], icons });
			registered = icons;
			redraw(icons);
		};
		take(manager.getCachedServices());
		const off = manager.on('shell:servicesUpdated', take);
		return () => {
			off();
		};
	}, []);
}

/** What a list answers to: the arrow keys walk these, in order, leaving out a row that is folding away. */
const STOPS = 'button:not([disabled]), input:not([disabled])';

/** Scrolls a list as far as `part` needs to show, its top first; nothing around the list moves. */
function reveal(list: HTMLElement | null, part: Element | null | undefined, smooth: boolean): void {
	if (!list || !part) return;
	const [at, to] = [list.getBoundingClientRect(), part.getBoundingClientRect()];
	const above = to.top - at.top;
	const by = above < 0 ? above : Math.max(0, Math.min(above, to.bottom - at.bottom + 8));
	if (!by) return;
	if (smooth && !reducedMotion()) list.scrollTo({ top: list.scrollTop + by, behavior: 'smooth' });
	else list.scrollTop += by;
}

/** What the open provider says and needs while it has no models to list. */
const Needs: React.FC<{ view: PanelView; state: EntryState }> = ({ view, state }) => {
	const { text, mark, action } = view.status;
	const said = mark === 'error' || action !== undefined;
	const line = (
		<p role={mark === 'error' ? 'alert' : undefined} className="rr-panes-line" data-lead={state === 'key' ? undefined : ''} data-strong={said ? '' : undefined}>
			{mark === 'error' && <AlertCircle size={13} aria-hidden />}
			<span>{state === 'key' && !said ? KEY_KEPT_TEXT : text}</span>
			{action}
		</p>
	);
	return (
		<div className={`rr-panes-needs${state === 'key' ? ' rr-panes-key' : ''}`}>
			{state !== 'key' && line}
			{view.control}
			{state === 'key' && line}
		</div>
	);
};

/** The shown kind's providers. It is drawn anew for each kind, so what it opens on is open at once. */
const Providers: React.FC<{ view: PanelView; foot: React.ReactNode }> = ({ view, foot }) => {
	const { kind, entries, viewed, current, models, locked } = view;
	const id = useId();
	const top = useRef<HTMLDivElement>(null);
	// the open provider, closed by a press on its own row
	const [shut, setShut] = useState<string>();
	const open = viewed === shut ? undefined : viewed;
	const state = entries.find((entry) => entry.id === viewed)?.state;
	const value = view.kinds.find((k) => k.id === kind)?.value;

	const before = useRef<{ open: string | undefined; state: EntryState | undefined }>();
	useLayoutEffect(() => {
		const was = before.current;
		before.current = { open, state };
		const list = top.current?.parentElement ?? null;
		const part = (): Element | null | undefined => top.current?.querySelector('[data-open]');
		if (!was) return reveal(list, part(), false);
		if (!open || (was.open === open && was.state === state)) return;
		// step: the focus follows what opened: to a key field, and from a key that was saved to the models it brought;
		// never from where the person went meanwhile
		if (mayMoveFocus(list) && (state === 'key' || (was.open === open && was.state === 'key'))) {
			const target = part()?.querySelector<HTMLElement>(state === 'key' ? 'form input' : '[aria-checked="true"]') ?? part()?.querySelector<HTMLElement>('button');
			target?.focus({ preventScroll: true });
			// a key moved here as it was typed goes on from its end
			if (target instanceof HTMLInputElement) target.setSelectionRange(target.value.length, target.value.length);
		}
		const timer = setTimeout(() => reveal(list, part(), true), FOLD_MS);
		return () => clearTimeout(timer);
	}, [open, state]);

	const press = (entry: PanelEntry): void => {
		if (locked) return;
		if (entry.id === open) return setShut(entry.id);
		setShut(undefined);
		if (entry.id !== viewed) view.choose(entry.id);
	};

	const row = (entry: PanelEntry): React.ReactNode => {
		const isOpen = entry.id === open;
		return (
			<div key={entry.id} data-open={isOpen ? '' : undefined}>
				<button type="button" className="rr-panes-row" aria-expanded={isOpen} aria-controls={isOpen ? `${id}${entry.id}` : undefined} aria-disabled={locked || undefined} onClick={() => press(entry)}>
					<span aria-hidden className="rr-panes-logo">
						<Icon name={entry.service} width={16} height={16} style={{ color: 'var(--rr-text-primary)' }} />
					</span>
					<span className="rr-panes-title rr-panes-cut">{entry.title}</span>
					{entry.service === RECOMMENDED_SERVICE && <span className="rr-panes-rec">{RECOMMENDED_TEXT}</span>}
					<span className="rr-panes-using rr-panes-cut">{entry.id === current && !isOpen ? value : ''}</span>
					<span className="rr-panes-state" data-todo={entry.state === 'ready' || entry.state === 'stuck' ? undefined : ''} title={entry.connectionText}>
						{STATE_TEXT[entry.state]}
					</span>
				</button>
				{/* two folds, so a key that was saved folds away as the models it brought open */}
				<div id={`${id}${entry.id}`} {...(isOpen ? {} : { inert: '' })}>
					<Fold open={isOpen && !!models} gap={0} still>
						<div role="radiogroup" aria-label={`${entry.title} models`} style={{ paddingBottom: 6 }}>
							{isOpen &&
								models?.rows.map((model) => (
									<button key={model.id} type="button" role="radio" aria-checked={model.id === models.chosen} aria-disabled={locked || undefined} className="rr-panes-row rr-panes-model" onClick={() => models.pick(model.id)}>
										<span className="rr-panes-slot">
											<Tick />
										</span>
										<span className="rr-panes-cut">{model.label}</span>
									</button>
								))}
						</div>
					</Fold>
					<Fold open={isOpen && !models} gap={0} still>
						{isOpen && <Needs view={view} state={entry.state} />}
					</Fold>
				</div>
			</div>
		);
	};

	return (
		<div ref={top}>
			{view.turnOff && (
				<button
					type="button"
					className="rr-panes-row"
					aria-pressed={current === undefined}
					aria-disabled={locked || undefined}
					onClick={() => {
						setShut(undefined);
						view.turnOff?.();
					}}
				>
					<span className="rr-panes-title">{OFF_TEXT[kind]}</span>
					<span className="rr-panes-using" />
					<span className="rr-panes-state" data-todo={current === undefined ? '' : undefined}>
						{current === undefined && <Tick />}
						Off
					</span>
				</button>
			)}
			{entries.map(row)}
			{entries.length === 0 && (
				<p className="rr-panes-line" style={{ padding: '0 10px' }}>
					{view.status.text}
				</p>
			)}
			{foot}
		</div>
	);
};

// =============================================================================
// THE PANES
// =============================================================================

export interface ModelPanesProps {
	view: PanelView;
	/** The kind whose choice was last saved: `on` while it says so, `n` counting the saves so each draws its check. */
	saved: { readonly kind: ModelKind; readonly n: number; readonly on: boolean } | null;
	/** The kinds lie in a row above the list. */
	narrow: boolean;
}

/**
 * The model panel in two panes. The kinds are tabs: the arrow keys along them show each, the one across goes into
 * the list, whose rows the arrows walk; back out of it is the other way across.
 */
export const ModelPanes: React.FC<ModelPanesProps> = ({ view, saved, narrow }) => {
	const { kind, kinds, locked } = view;
	useNodeIcons();
	const id = useId();
	const tabId = (k: ModelKind): string => `${id}${k}`;
	const right = useRef<HTMLDivElement>(null);
	const at = kinds.findIndex((k) => k.id === kind);
	const state = view.entries.find((entry) => entry.id === view.viewed)?.state;

	const manage = (
		<button type="button" className="rr-panes-manage" aria-disabled={locked || undefined} onClick={() => locked || view.toConnections()}>
			{MANAGE_TEXT}
		</button>
	);
	const list = <Providers view={view} foot={narrow && manage} />;

	// step: the list of the kind just left stays as it was last drawn while it fades under the new one
	const drawn = useRef<React.ReactNode>(list);
	const [shown, setShown] = useState(kind);
	const [leaving, setLeaving] = useState<{ kind: ModelKind; list: React.ReactNode } | null>(null);
	const [moved, setMoved] = useState(false);
	if (shown !== kind) {
		setShown(kind);
		setMoved(true);
		setLeaving({ kind: shown, list: drawn.current });
	}
	useLayoutEffect(() => {
		drawn.current = list;
	});
	useEffect(() => {
		if (!leaving) return;
		const timer = setTimeout(() => setLeaving(null), reducedMotion() ? 0 : 160);
		return () => clearTimeout(timer);
	}, [leaving]);

	const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>): void => {
		if (e.nativeEvent.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
		const from = document.activeElement;
		const go = (to: Element | null | undefined): void => {
			if (!(to instanceof HTMLElement)) return;
			e.preventDefault();
			to.focus();
		};
		const stops = [...(right.current?.querySelectorAll(STOPS) ?? [])].filter((stop) => !stop.closest('[inert]'));
		if (from?.getAttribute('role') === 'tab') {
			const [back, on, into] = narrow ? ['ArrowLeft', 'ArrowRight', 'ArrowDown'] : ['ArrowUp', 'ArrowDown', 'ArrowRight'];
			if (e.key === into) return go(stops.find((stop) => stop.getAttribute('aria-checked') === 'true') ?? stops[0]);
			const to = e.key === on ? (at + 1) % kinds.length : e.key === back ? (at + kinds.length - 1) % kinds.length : e.key === 'Home' ? 0 : e.key === 'End' ? kinds.length - 1 : -1;
			if (to < 0) return;
			view.showKind(kinds[to].id);
			go(document.getElementById(tabId(kinds[to].id)));
			return;
		}
		const i = from ? stops.indexOf(from) : -1;
		if (i < 0) return;
		const tab = document.getElementById(tabId(kind));
		if (e.key === 'ArrowDown') go(stops[Math.min(i + 1, stops.length - 1)]);
		else if (e.key === 'ArrowUp') go(i === 0 && narrow ? tab : stops[Math.max(i - 1, 0)]);
		else if (e.key === 'ArrowLeft' && !narrow && !(from instanceof HTMLInputElement)) go(tab);
	};

	const layers = [...(leaving && leaving.kind !== kind ? [leaving] : []), { kind, list }];
	const savedKind = saved?.on ? kinds.find((k) => k.id === saved.kind) : undefined;
	return (
		<div ref={view.root} className="rr-panes" data-narrow={narrow ? '' : undefined} onKeyDown={onKeyDown}>
			<style>{CSS}</style>
			<div className="rr-panes-left">
				<div role="tablist" aria-label="Models" aria-orientation={narrow ? 'horizontal' : 'vertical'} className="rr-panes-kinds">
					<span aria-hidden className="rr-panes-mark" style={{ transform: narrow ? `translateX(calc(${at} * (100% + ${KIND_GAP}px)))` : `translateY(${at * (KIND_HEIGHT + KIND_GAP)}px)` }} />
					{kinds.map((k) => (
						<button
							key={k.id}
							id={tabId(k.id)}
							type="button"
							role="tab"
							className="rr-panes-kind"
							aria-selected={k.id === kind}
							aria-controls={`${id}list`}
							tabIndex={k.id === kind ? 0 : -1}
							data-saved={savedKind?.id === k.id ? '' : undefined}
							title={k.blocked ?? k.value}
							// a tray that opens on a key field or a connection to finish starts there, else on its kind
							{...(k.id === kind && (!state || state === 'ready' || state === 'stuck') ? { [FIRST]: '' } : {})}
							onClick={() => view.showKind(k.id)}
						>
							<span className="rr-panes-name">
								{k.label}
								<span aria-hidden className="rr-panes-word">
									Saved
								</span>
							</span>
							<span className="rr-panes-value">
								<span className="rr-panes-tick">
									<Tick key={saved?.kind === k.id ? saved.n : 0} />
								</span>
								{k.blocked !== undefined && savedKind?.id !== k.id && <TriangleAlert size={12} className="rr-panes-warn" aria-label="Cannot run now" />}
								<span className="rr-panes-cut">{k.value}</span>
							</span>
						</button>
					))}
				</div>
				{!narrow && manage}
			</div>
			<div ref={right} id={`${id}list`} role="tabpanel" aria-labelledby={tabId(kind)} className="rr-panes-right">
				{layers.map((layer) => (
					<div key={layer.kind} className="rr-panes-layer" data-move={layer.kind !== kind ? 'out' : moved ? 'in' : undefined} {...(layer.kind !== kind ? { inert: '' } : {})}>
						{layer.list}
					</div>
				))}
			</div>
			<p role="status" style={commonStyles.srOnly}>
				{savedKind && savedKind.id !== 'coding' ? `Saved. ${savedKind.label}: ${savedKind.value}.` : ''}
			</p>
		</div>
	);
};
