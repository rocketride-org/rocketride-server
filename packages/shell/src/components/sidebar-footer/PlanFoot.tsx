// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * PlanFoot: the classic sidebar's foot for an app that asks for the plan
 * there (AppLayout's `sidebarFoot="plan"`).
 *
 * Top to bottom: the platform's announcements as a deck whose edges show
 * behind the plan card, then the org's plan and tokens. The plan card never
 * moves: the raised announcement covers the end of the list above it instead.
 * deckMotion.ts moves the deck. The account menu lists the documentation.
 *
 * The plan card is one object at every sidebar width. Collapsed, it is as wide
 * as the rail: its words are gone, the same bar stands upright and a short
 * count sits under it. It is then one button that opens the sidebar, with the
 * details in a tooltip; the announcements stay tucked behind it.
 *
 * Shell-internal: Sidebar.tsx renders it, and it is not on the api.ts
 * surface.
 */

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeSanitize from 'rehype-sanitize';
import { ConnectionManager } from '../../connection/connection';
import { newestAnnouncements, useAnnouncements } from '../../hooks/useAnnouncements';
import type { Announcement } from '../../hooks/useAnnouncements';
import { formatCount } from '../../modules/account/components/billingReads';
import { STATUS_WORDS, usePlanState } from '../../modules/billing/components/PlanTokensCard';
import type { PlanState } from '../../modules/billing/components/PlanTokensCard';
import { nextPeriodDay } from '../../modules/account/components/BillingCards';
import { parseWireDate } from '../../modules/account/components/shared';
import { alertWords, compactCount, PLAN_ACTION_LABEL, planActions, planAlert, planName, planSummary, ringPercent, ringValueText, tokensLeft } from '../../modules/billing/planBox';
import type { PlanAction } from '../../modules/billing/planBox';
import { holdsPlatformPlan } from '../../modules/billing/platform';
import type { PlatformPlan } from '../../modules/billing/platform';
import { installKeyboardMode, KBD_ATTR } from '../../util/keyboardMode';
import type { SidebarPrefsMap } from '../../workspace/devToolPins';
import { appPartition } from '../../workspace/workspaceStore';
import { AnchoredPopup } from '../AnchoredPopup';
import { BxX } from '../BoxIcon';
import { Button } from '../button/Button';
import { realmPrefsHub, typedPrefs } from '../workspace/prefsStore';
import { usePref } from '../workspace/usePref';
import { useWorkspace } from '../workspace/WorkspaceContext';
import { AnnouncementImage } from './SidebarFooter';
import { DeckMotion } from './deckMotion';
import { DK, injectDeckStyles, RAIL_ATTR } from './deckStyles';

/** The most announcements the deck holds. */
const MAX_CARDS = 4;

/** No announcement dismissed: one array, so the list is not worked out again on every render. */
const NONE: string[] = [];

/** How long the pointer rests on the collapsed card before its details show, in ms. */
const TIP_DELAY_MS = 150;

// =============================================================================
// AN ANNOUNCEMENT
// =============================================================================

/** Announcement markdown on a card: one run of text, so it can be cut at two lines; its links open like Learn more. */
const cardMarkdown = {
	img: ({ src, alt }: React.ImgHTMLAttributes<HTMLImageElement>) => <AnnouncementImage src={src} alt={alt} />,
	p: ({ children }: React.HTMLAttributes<HTMLParagraphElement>) => <span>{children} </span>,
	a: ({ href, children }: React.AnchorHTMLAttributes<HTMLAnchorElement>) => (
		<a href={href} target="_blank" rel="noopener noreferrer" data-hold="">
			{children}
		</a>
	),
};

/** Renders one announcement string as markdown, as the ticker does. */
const CardMarkdown: React.FC<{ children: string }> = ({ children }) => (
	<ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeSanitize]} components={cardMarkdown}>
		{children}
	</ReactMarkdown>
);

/**
 * An announcement's title with its leading icon taken off: the feed names the
 * kind of announcement there ("Watch"), which a card says on its own line.
 *
 * @param title - The title's markdown.
 * @returns The icon's address and name, when the title starts with one, and the rest.
 */
function splitTitle(title: string): { icon?: string; kind?: string; text: string } {
	const lead = /^\s*!\[([^\]]*)\]\(([^)\s]+)\)\s*/.exec(title);
	return lead ? { icon: lead[2], kind: lead[1], text: title.slice(lead[0].length) } : { text: title };
}

/**
 * The day an announcement began ("Dec 4"). The feed gives midnight UTC, so
 * the day is read in UTC: elsewhere it would be the day before.
 *
 * @param from - Its valid_from.
 * @returns The day, or '' without a readable date.
 */
function dayOf(from: string | undefined): string {
	const at = Date.parse(from ?? '');
	return Number.isNaN(at) ? '' : new Date(at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

/**
 * One card. Every card carries its own dots, so they travel with it. The veil
 * comes last: the motion dims the card by it.
 */
const AnnouncementCard: React.FC<{ item: Announcement; items: Announcement[] }> = ({ item, items }) => {
	const { icon, kind, text } = splitTitle(item.title);
	const line = [kind, dayOf(item.valid_from)].filter(Boolean).join(', ');
	return (
		<article className={DK.card} data-id={item.id}>
			<div className={DK.kind}>
				{icon && <AnnouncementImage src={icon} size={13} />}
				<span>{line}</span>
			</div>
			<div className={DK.title}>
				<CardMarkdown>{text}</CardMarkdown>
			</div>
			<div className={DK.body}>
				<CardMarkdown>{item.body}</CardMarkdown>
			</div>
			<div className={DK.foot}>
				{item.link && /^https?:\/\//i.test(item.link) && (
					<a className={DK.more} href={item.link} target="_blank" rel="noopener noreferrer" data-hold="">
						Learn more
					</a>
				)}
				{items.length > 1 && (
					<span className={DK.dots} data-hold="">
						{items.map((other, i) => (
							<button key={other.id} type="button" className={DK.dot} data-to={other.id} aria-current={other === item ? 'true' : undefined} aria-label={`Announcement ${i + 1} of ${items.length}`} />
						))}
					</span>
				)}
			</div>
			{item.dismissable !== false && (
				<button type="button" className={DK.close} data-hold="" aria-label="Dismiss announcement" title="Dismiss">
					<BxX size={14} />
				</button>
			)}
			<div className={DK.veil} />
		</article>
	);
};

// =============================================================================
// THE DECK
// =============================================================================

/** Props for {@link AnnouncementDeck}. */
interface AnnouncementDeckProps {
	/** The announcements to show, in order. */
	items: Announcement[];
	/** Records that the person closed one. */
	onDismiss: (id: string) => void;
	/** Focuses what follows the deck, once its last card is closed. */
	focusAfter: () => void;
	/** The sidebar is collapsed: the deck stays shut behind the plan card. */
	collapsed: boolean;
	/** The plan card the deck sits behind. */
	children: React.ReactNode;
}

/** The announcements behind the plan card. With none, the plan card alone. */
const AnnouncementDeck: React.FC<AnnouncementDeckProps> = ({ items, onDismiss, focusAfter, collapsed, children }) => {
	const root = useRef<HTMLDivElement>(null);
	const stack = useRef<HTMLDivElement>(null);
	const ghosts = useRef<HTMLDivElement>(null);
	const edge = useRef<HTMLButtonElement>(null);
	const motion = useRef<DeckMotion | null>(null);
	// Read when the motion calls back, so new callbacks do not start it again
	const calls = useRef({ onDismiss, focusAfter });
	calls.current = { onDismiss, focusAfter };
	injectDeckStyles();

	useLayoutEffect(() => {
		if (!root.current || !stack.current || !ghosts.current || !edge.current) return undefined;
		installKeyboardMode();
		const deck = new DeckMotion({
			root: root.current,
			stack: stack.current,
			ghosts: ghosts.current,
			edge: edge.current,
			onDismiss: (id) => calls.current.onDismiss(id),
			focusAfter: () => calls.current.focusAfter(),
		});
		motion.current = deck;
		return () => {
			deck.destroy();
			motion.current = null;
		};
	}, []);

	// The cards changed: place the new ones before they are painted, and close the gaps of those that went
	const ids = items.map((item) => item.id).join('\n');
	useLayoutEffect(() => motion.current?.sync(), [ids]);

	// The sidebar closed around an open deck
	useLayoutEffect(() => {
		if (collapsed) motion.current?.shut();
	}, [collapsed]);

	const peek = items.length > 1 ? 11 : items.length === 1 ? 6 : 0;
	return (
		<div ref={root} className={DK.root} {...{ [RAIL_ATTR]: collapsed ? '' : undefined }} style={{ '--rr-sd-peek': `${peek}px` } as CSSProperties}>
			<div className={DK.shade} />
			<div className={DK.bridge} />
			<button ref={edge} type="button" className={DK.edge} hidden={items.length === 0 || collapsed} aria-label="Show announcements" aria-expanded="false" />
			<div ref={stack} className={DK.stack} role="group" aria-label="Announcements">
				{items.map((item) => (
					<AnnouncementCard key={item.id} item={item} items={items} />
				))}
			</div>
			<div ref={ghosts} className={`${DK.stack} ${DK.ghosts}`} aria-hidden="true" />
			{children}
		</div>
	);
};

// =============================================================================
// THE PLAN CARD
// =============================================================================

/**
 * When the plan's next tokens come, for the collapsed card's details.
 *
 * @param plan - The org's plan.
 * @returns E.g. "Adds 30,000 on 1 January", or '' when the day is not known or has passed.
 */
function nextTokens(plan: PlatformPlan): string {
	const a = plan.allowance;
	const day = nextPeriodDay(plan);
	if (!a?.periodStart || !day || parseWireDate(a.periodStart).getTime() + a.periodDays * 86_400_000 < Date.now()) return '';
	return `${holdsPlatformPlan(plan) ? 'Adds' : 'Tops up to'} ${formatCount(a.tokens)} on ${day}`;
}

/** What {@link RailButton} says and does. */
interface RailButtonProps {
	/** The plan and the tokens left, in one line. */
	summary: string;
	/** The details, a line each; the first is the plan's name. */
	lines: string[];
	/** Opens the sidebar. */
	onExpand: () => void;
}

/** The whole collapsed card as one button: a press opens the sidebar, and the pointer or the keyboard's focus shows the details. */
const RailButton: React.FC<RailButtonProps> = ({ summary, lines, onExpand }) => {
	const button = useRef<HTMLButtonElement>(null);
	const [tip, setTip] = useState(false);
	const timer = useRef(0);
	const hide = useCallback(() => {
		window.clearTimeout(timer.current);
		setTip(false);
	}, []);
	useEffect(() => () => window.clearTimeout(timer.current), []);
	const [name, ...rest] = lines;
	return (
		<>
			<button
				ref={button}
				type="button"
				className={DK.hit}
				aria-label={`${summary} Open the sidebar`}
				aria-describedby={tip ? TIP_ID : undefined}
				onClick={onExpand}
				onPointerEnter={(event) => {
					if (event.pointerType === 'mouse') timer.current = window.setTimeout(() => setTip(true), TIP_DELAY_MS);
				}}
				onPointerLeave={hide}
				onFocus={() => document.documentElement.hasAttribute(KBD_ATTR) && setTip(true)}
				onBlur={hide}
			/>
			{/* Beside the card: the popup is measured above it, then dropped by its own height */}
			<AnchoredPopup anchorRef={button} open={tip} onClose={hide} placement="above" gap={0} style={{ marginLeft: 47, transform: 'translateY(100%)', pointerEvents: 'none' }}>
				<div id={TIP_ID} role="tooltip" className={DK.tip}>
					<b>{name}</b>
					{rest.map((line) => (
						<span key={line}>{line}</span>
					))}
				</div>
			</AnchoredPopup>
		</>
	);
};

/** The details' element id: a page has one sidebar. */
const TIP_ID = 'rr-sd-plan-tip';

/** How the details say each way to get more tokens. */
const OPEN_TO: Record<PlanAction, string> = { choose: 'Open the sidebar to choose a plan', manage: 'Open the sidebar to manage the plan', tokens: 'Open the sidebar to buy tokens' };

/** Props for {@link PlanFootCard}. */
export interface PlanFootCardProps {
	/** The org's plan and tokens. */
	state: PlanState;
	/** The sidebar is collapsed. */
	collapsed: boolean;
	/** How many announcements sit behind the card. */
	announcements: number;
	/** Opens the sidebar. */
	onExpand: () => void;
}

/**
 * The org's plan, a meter of the tokens left, and the one button the plan's
 * rules give (planBox.ts): none for a plan in good order, and none for a
 * member who is not an admin of the org. Collapsed, the same elements stand in
 * the rail's width (deckStyles.ts).
 */
export const PlanFootCard: React.FC<PlanFootCardProps> = ({ state, collapsed, announcements, onExpand }) => {
	const { plan, tokens, isAdmin, added, onChoosePlan, onOpenBilling, onBuyTokens } = state;
	const held = holdsPlatformPlan(plan);
	const allowance = plan.allowance?.tokens ?? null;
	const alert = planAlert(held, plan.status, tokens, allowance);
	const { big } = planActions(held, alert, isAdmin);
	const percent = ringPercent(tokens, allowance);
	const status = held ? STATUS_WORDS[plan.status]?.word : undefined;
	const name = planName(plan);
	// The rail says nothing of the balance beyond its bar and count, but a payment past due shows there too
	const due = alert === 'due' ? alert : null;
	const lines = [name, alertWords(due), tokensLeft(tokens, allowance), nextTokens(plan), announcements ? `${announcements} announcement${announcements === 1 ? '' : 's'}` : '', big ? OPEN_TO[big] : ''].filter(Boolean);
	return (
		<>
		{collapsed && <RailButton summary={planSummary(name, tokens, allowance, due)} lines={lines} onExpand={onExpand} />}
		<section className={DK.plan} aria-label="Plan and tokens">
			<div className={DK.planTop}>
				<span className={DK.planName}>{name}</span>
				{/* One word at most beside the name, so what a purchase added never changes the card's height */}
				{added != null ? (
					<span className={`${DK.planNote} ${DK.added}`} role="status">
						+{formatCount(added)} added
					</span>
				) : alert ? (
					<span className={DK.planNote}>{alertWords(alert)}</span>
				) : (
					status && <span className={`${DK.planNote} ${DK.quiet}`}>{status}</span>
				)}
			</div>
			<div className={DK.meter} role="meter" aria-label="Tokens left" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} aria-valuetext={ringValueText(tokens, allowance, alert)}>
				<span style={{ width: `${percent}%` }} />
			</div>
			<div className={DK.left}>{tokensLeft(tokens, allowance)}</div>
			{big && (
				<div className={DK.action}>
					<div>
						<Button onClick={{ choose: onChoosePlan, manage: onOpenBilling, tokens: onBuyTokens }[big]}>{PLAN_ACTION_LABEL[big]}</Button>
					</div>
				</div>
			)}
			<div className={DK.count} aria-hidden="true">
				{compactCount(tokens)}
			</div>
			{collapsed && due && (
				<span className={DK.due} aria-hidden="true">
					!
				</span>
			)}
		</section>
		</>
	);
};

// =============================================================================
// THE FOOT
// =============================================================================

/**
 * The announcements the person has not closed in this app, and how to close
 * one. The closed ids live in the app's own prefs, so they follow the person
 * to every browser. None show until those prefs have loaded: a closed one
 * would otherwise come back for a moment.
 */
function useOpenAnnouncements(): { items: Announcement[]; dismiss: (id: string) => void } {
	const { activeAppId, loadedApps } = useWorkspace();
	const live = useAnnouncements();
	const prefs = useMemo(() => typedPrefs<SidebarPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(appPartition(activeAppId))), [activeAppId]);
	const dismissed = usePref(prefs, 'dismissedAnnouncements') ?? NONE;
	const [loaded, setLoaded] = useState<typeof prefs | null>(null);
	useEffect(() => {
		let current = true;
		void prefs.ready.then(() => current && setLoaded(prefs));
		return () => {
			current = false;
		};
	}, [prefs]);

	// An app with its own brand can keep the platform's announcements out, as it can the ticker
	const hidden = !!loadedApps[activeAppId]?.branding?.hideAnnouncements || loaded !== prefs;
	const items = useMemo(() => (hidden ? [] : newestAnnouncements(live, dismissed, MAX_CARDS)), [hidden, live, dismissed]);
	const dismiss = useCallback(
		(id: string) => {
			// Ids the feed no longer carries are dropped, so the list does not grow for ever
			const kept = (prefs.get('dismissedAnnouncements') ?? NONE).filter((other) => other !== id && live.some((a) => a.id === other));
			prefs.set('dismissedAnnouncements', [...kept, id]);
		},
		[prefs, live]
	);
	return { items, dismiss };
}

/**
 * The foot itself. The sidebar renders it only for an org with a plan to show.
 *
 * @param props - Whether the sidebar is collapsed, and what opens it.
 * @returns The deck and the plan card, or null while there is no plan.
 */
export const PlanFoot: React.FC<{ collapsed: boolean; onExpand: () => void }> = ({ collapsed, onExpand }) => {
	const state = usePlanState();
	const { items, dismiss } = useOpenAnnouncements();
	const foot = useRef<HTMLDivElement>(null);
	// The account row follows the foot, in the footer that holds both
	const focusAccount = useCallback(() => foot.current?.parentElement?.querySelector<HTMLElement>('[role="button"][aria-haspopup="menu"]')?.focus({ preventScroll: true }), []);
	// A press on the collapsed card opens the sidebar and is gone with it: the focus goes to the card's button, else on
	const pressed = useRef(false);
	const expand = useCallback(() => {
		pressed.current = true;
		onExpand();
	}, [onExpand]);
	useEffect(() => {
		if (collapsed || !pressed.current) return;
		pressed.current = false;
		const action = foot.current?.querySelector<HTMLElement>(`.${DK.action} button`);
		if (action) action.focus({ preventScroll: true });
		else focusAccount();
	}, [collapsed, focusAccount]);
	if (!state) return null;
	return (
		<div ref={foot}>
			<AnnouncementDeck items={items} onDismiss={dismiss} focusAfter={focusAccount} collapsed={collapsed}>
				<PlanFootCard state={state} collapsed={collapsed} announcements={items.length} onExpand={expand} />
			</AnnouncementDeck>
			{state.dialog}
		</div>
	);
};
