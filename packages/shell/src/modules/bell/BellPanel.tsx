// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BELL PANEL - "Notifications": the two sections, or all caught up
// =============================================================================
//
// The panel's contents only: the box around it is the host's (the frame's
// top-right box, or the bell's own popup). It reads the lines itself, marks
// them seen while it is open, and every line opens something, then closes
// the panel.

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Bell as BellIcon, CreditCard, Users } from 'lucide-react';

import { ConnectionManager } from '../../connection/connection';
import { useOptionalWorkspace } from '../../components/workspace/WorkspaceContext';
import type { AppManifestEntry } from '../../components/workspace/types';
import { useAuthUser } from '../../hooks/useAuthUser';
import { awaitsSubscription } from '../../util/appServing';
import { installKeyboardMode } from '../../util/keyboardMode';
import { openBillingSettings } from '../billing/components/PlanTokensCard';
import { readLayout } from '../desktop/groups';
import { isAgent, switchAppRequestOf } from '../desktop/launch';
import { openAppInfo } from '../desktop/openAppInfo';
import { TileIcon, tileToneOf } from '../desktop/TileIcon';
import { REQUESTS_SECTION_ID } from '../requests/RequestsSettings';
import { injectBellSheet } from './bellSheet';
import { lineText, metaLine, relTime, sections } from './inboxModel';
import type { DesktopFacts, InboxLine } from './inboxModel';
import { useInbox } from './useInbox';

// =============================================================================
// THE CLICK
// =============================================================================

/** Whether the bell was last pressed from the keyboard: only then does focus land on the first line. */
let openedByKey = false;

/**
 * Notes how the bell was pressed, for the panel it opens.
 *
 * @param byKey - True for a press from the keyboard (Enter or Space).
 */
export function noteBellPress(byKey: boolean): void {
	openedByKey = byKey;
}

/**
 * Runs a row's click. Billing lines open Settings on Billing, a request to
 * answer opens Settings on Requests, an answered request, a team's add,
 * version change or removal open the app's Info on the Desktop, and a
 * granted agent opens in its app. Joining a team opens nothing more: the
 * Desktop it points at is already there.
 *
 * @param l - The clicked line.
 * @param entry - The line's app, as the workspace lists it, if it does.
 */
export function openLine(l: InboxLine, entry?: AppManifestEntry): void {
	const cm = ConnectionManager.getInstance();
	switch (l.kind) {
		case 'tokens':
		case 'payment_failed':
			openBillingSettings();
			return;
		case 'asked':
			cm.emit('shell:openOverlay', { id: 'settings', section: REQUESTS_SECTION_ID });
			return;
		case 'team_joined':
			return;
		case 'request':
			if (l.status === 'granted' && entry && isAgent(entry)) {
				cm.emit('shell:switchApp', switchAppRequestOf(entry));
				return;
			}
			openAppInfo(l.app.id);
			return;
		default:
			openAppInfo(l.app.id);
	}
}

// =============================================================================
// PARTS
// =============================================================================

/**
 * A row's lead: the app's tile icon, or a glyph for a line with no app.
 *
 * @param props - The line, its app and the workspace's developer id.
 * @returns The 32px lead.
 */
function Lead({ line, entry, developerId }: { line: InboxLine; entry?: AppManifestEntry; developerId?: string | null }): React.ReactElement {
	if (line.kind === 'tokens' || line.kind === 'payment_failed') {
		return (
			<span className="rr-dk-nt-glyph">
				<CreditCard size={16} aria-hidden="true" />
			</span>
		);
	}
	if (line.kind === 'team_joined') {
		return (
			<span className="rr-dk-nt-glyph">
				<Users size={16} aria-hidden="true" />
			</span>
		);
	}
	if (!('app' in line)) {
		return (
			<span className="rr-dk-nt-glyph">
				<BellIcon size={16} aria-hidden="true" />
			</span>
		);
	}
	return <TileIcon size={32} src={entry?.icon} tone={tileToneOf(entry ?? line.app, developerId)} agent={!!entry && isAgent(entry)} />;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link BellPanel}. */
export interface BellPanelProps {
	/** Called after a line was opened: the host closes its box. */
	onClose(): void;
	/** A phone: the panel sits in a bottom sheet, and each line's time ends its meta line. */
	compact?: boolean;
}

/** The tallest the list grows, in px. */
const MAX_HEIGHT = 560;
/** The tallest it grows in a bottom sheet, in px. */
const MAX_HEIGHT_COMPACT = 640;

/**
 * The bell's panel: "Waiting on you" and "Earlier", each only when it has
 * lines, or "You're all caught up". Opening it marks every line seen.
 *
 * @param props - {@link BellPanelProps}.
 * @returns The panel.
 */
export function BellPanel({ onClose, compact = false }: BellPanelProps): React.ReactElement {
	const { lines, failed, markSeen } = useInbox();
	const manifest = useOptionalWorkspace()?.appManifest;
	const developerId = useAuthUser()?.organization?.developerId;
	const ref = useRef<HTMLDivElement>(null);
	const [scrolled, setScrolled] = useState(false);
	const [maxHeight, setMaxHeight] = useState(compact ? MAX_HEIGHT_COMPACT : MAX_HEIGHT);

	useLayoutEffect(() => {
		injectBellSheet();
		installKeyboardMode();
	}, []);

	// Lines the panel's own read brings in are on screen too, so they are seen as well (markSeen follows the lines)
	useEffect(() => {
		markSeen();
	}, [markSeen]);

	// The list fits the window under the box's top (no ResizeObserver: measured after each render and on resize)
	useLayoutEffect(() => {
		const fit = () => {
			const el = ref.current;
			if (!el) return;
			const room = compact ? window.innerHeight * 0.85 : window.innerHeight - el.getBoundingClientRect().top - 8;
			const next = Math.max(120, Math.round(Math.min(compact ? MAX_HEIGHT_COMPACT : MAX_HEIGHT, room)));
			setMaxHeight((h) => (h === next ? h : next));
		};
		fit();
		window.addEventListener('resize', fit);
		return () => window.removeEventListener('resize', fit);
	});

	// Focus moves into the panel when it opens; opened from the keyboard, on to the first line once the lines are in
	const byKey = useRef(openedByKey);
	const focused = useRef(false);
	useEffect(() => {
		ref.current?.focus({ preventScroll: true });
	}, []);
	useEffect(() => {
		const el = ref.current;
		if (!el || !byKey.current || focused.current) return;
		const first = el.querySelector<HTMLElement>('.rr-dk-nt-go') ?? el.querySelector<HTMLElement>('.rr-dk-nt-empty');
		if (!first) return;
		focused.current = true;
		if (document.activeElement === el) first.focus({ preventScroll: true });
	});

	// What the meta line reads about the person's own Desktop: the group an app sits in, and whether it waits on a subscription
	const byId = useMemo(() => new Map((manifest ?? []).map((e) => [e.id, e])), [manifest]);
	const rawLayout = (ConnectionManager.getInstance().getAccountInfo() as { desktopLayout?: unknown } | null)?.desktopLayout;
	const desk = useMemo<DesktopFacts>(() => {
		const layout = readLayout(rawLayout);
		return {
			groupOf: (appId) => {
				const group = layout?.groups.find((g) => g.apps.some((a) => a.id === appId));
				return group ? group.name : null;
			},
			locked: (appId) => awaitsSubscription(byId.get(appId)),
		};
	}, [byId, rawLayout]);

	const open = useCallback(
		(l: InboxLine) => {
			onClose();
			openLine(l, 'app' in l ? byId.get(l.app.id) : undefined);
		},
		[onClose, byId],
	);

	const row = (l: InboxLine) => {
		const { text, sub } = lineText(l);
		const time = relTime(l.at);
		const entry = 'app' in l ? byId.get(l.app.id) : undefined;
		return (
			<li key={l.key} className="rr-dk-nt-row">
				<span className="rr-dk-nt-lead" aria-hidden="true">
					<Lead line={l} entry={entry} developerId={developerId} />
				</span>
				<div className="rr-dk-nt-main">
					<button type="button" className="rr-dk-nt-go" onClick={() => open(l)}>
						<span className="rr-dk-nt-text">{text}</span>
						{sub && <span className="rr-dk-nt-sub">{sub}</span>}
						<span className="rr-dk-nt-meta">{metaLine(l, desk, compact ? time : undefined)}</span>
					</button>
				</div>
				<span className="rr-dk-nt-side">
					<time className="rr-dk-nt-time" dateTime={new Date(l.at * 1000).toISOString()}>
						{time}
					</time>
				</span>
			</li>
		);
	};

	const section = (heading: string, id: string, list: InboxLine[]) =>
		list.length > 0 && (
			<section className="rr-dk-nt-sec" aria-labelledby={`rr-dk-nt-${id}`}>
				<h3 id={`rr-dk-nt-${id}`}>{heading}</h3>
				<ul className="rr-dk-nt-rows">{list.map(row)}</ul>
			</section>
		);

	let body: React.ReactNode = null;
	if (lines && lines.length > 0) {
		const { waiting, earlier } = sections(lines);
		body = (
			<>
				{section('Waiting on you', 'wait', waiting)}
				{section('Earlier', 'earlier', earlier)}
			</>
		);
	} else if (lines || failed) {
		body = failed ? (
			<p className="rr-dk-nt-empty" tabIndex={-1}>
				<b>Couldn&apos;t load notifications</b>
				Try again in a moment.
			</p>
		) : (
			<p className="rr-dk-nt-empty" tabIndex={-1}>
				<b>You&apos;re all caught up</b>
				New notifications show up here.
			</p>
		);
	}

	return (
		<div
			ref={ref}
			role="dialog"
			aria-label="Notifications"
			tabIndex={-1}
			className={`rr-dk-nt${scrolled ? ' is-scrolled' : ''}${compact ? ' is-compact' : ''}`}
			style={{ maxHeight }}
			onScroll={(e) => setScrolled(e.currentTarget.scrollTop > 0)}
		>
			<header className="rr-dk-nt-head">
				<h2>Notifications</h2>
			</header>
			{body}
		</div>
	);
}
