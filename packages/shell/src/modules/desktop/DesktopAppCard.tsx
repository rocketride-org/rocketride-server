// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP APP CARD — one launchable app tile on the shared desktop
// =============================================================================
//
// Two looks. Details: the icon, then the name, two lines of description and
// the status line. Icons: the icon with the name and the status line under
// it. No fill at rest, a soft fill under the pointer. Everything a person does
// TO a tile is in its menu (the round dots, a right-click, or Enter while the
// Desktop is being edited); the menu's Info opens a sheet with the version.
//
// Accessibility: the tile itself is not the control. A transparent button
// covers it and opens the app; the dots and an acting status line are sibling
// controls raised above it.

import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from 'react';
import { Minus, MoreHorizontal } from 'lucide-react';
import { CommandException } from 'rocketride';
import { showConfirmDialog } from '../../components/modal/confirmService';
import { showToast } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { awaitsSubscription, checkoutAppOf } from '../../util/appServing';
import * as myRequests from '../requests/myRequests';
import { dayOf, isOrgAdminOf, needsAppRequest, requestedLabel } from '../requests/requestRule';
import { isAgent } from './launch';
import { readLayout } from './groups';
import { removeNeedsConfirm, tileActions } from './tileActions';
import { fromNames, listNames, removedLine, removeSticks } from './tileFrom';
import { TileIcon, tileToneOf } from './TileIcon';
import { TileInfo, INFO_BUTTON, INFO_BUTTON_INK } from './TileInfo';
import { ShareConfirm, publisherOf, readShareState, type ShareState } from './ShareConfirm';
import { shareKind } from './shareBox';
import { canShare, shareTargets, type ShareTarget } from './teamShare';
import { TileMenu } from './TileMenu';
import { TileStatus, planStatus, updateStatus } from './TileStatus';
import { TILE, TILE_IS, injectTileStyles } from './tileStyles';
import { settleWrite } from './adapter';
import { pageSeconds, swingOf } from './wobble';
import type { Day1TileSize } from './day1Layout';
import type { TileStyle } from './tileStyle';
import type { DesktopApp, DesktopAdapter } from './types';
import type { TileUpdateReady } from '../../components/workspace/types';

// =============================================================================
// TYPES
// =============================================================================

/** Props for one desktop app card. */
export interface DesktopAppCardProps {
	/** App facts to render; `public` is the manifest entry's audience flag (false on a tile listed by pin); `mode` its monetization model. */
	app: DesktopApp & { public?: boolean; mode?: string; appStatus?: string; updateReady?: TileUpdateReady };
	/** Called when the user activates the card. */
	onLaunch: (appId: string) => void;
	/** Server adapter (the view always supplies one). */
	adapter: DesktopAdapter;
	/** Subscription status (e.g. "subscribed", "free", "past_due"). */
	status?: string;
	/** Allow Remove in the tile menu. */
	allowRemove: boolean;
	/** Theme-adaptive icon override; default is the manifest icon. */
	resolveIcon?: (app: DesktopApp) => string | undefined;
	/** Entrance or landing style from useStaggerReveal: spread onto the root. */
	animStyle?: CSSProperties;
	/** The tile is arriving (it lands with its own drop, so a change of places does not pop it in). */
	arriving?: boolean;
	/** Show the dots without a pointer over the tile (the guided tour points at them). */
	tourDots?: boolean;
	/** Whether the tile's menu is open (the view keeps one open at a time). Absent with `onMenu`: the card keeps its own. */
	menuOpen?: boolean;
	/** Told when the tile's menu opens or closes. */
	onMenu?: (open: boolean) => void;
	/** The tile's look: 'cards' (Details; the default) or 'icons'. */
	look?: TileStyle;
	/** Move to group in the menu: the person's groups, the one the tile is in, and what a pick does. Absent: no Move to. */
	moveTo?: {
		groups: { id: string; name: string }[];
		current: string;
		onMove: (gid: string) => void;
		onNew: () => void;
	};
	/** The group the tile is in (a drag reads it). */
	gid?: string;
	/** A press on the tile: where a hold or a drag starts. Absent: the tile cannot be dragged. */
	onPress?: (e: React.PointerEvent<HTMLElement>) => void;
	/** Alt and an arrow on the focused tile: move it one place. Absent: no keyboard moves. */
	onKeyMove?: (key: 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown') => void;
	/** The hold: the icon eases down while a press waits ('pressing'), then stays still under the pointer ('held'). */
	cue?: 'pressing' | 'held' | null;
	/** This tile is being dragged: its own place is drawn faint. */
	placeholder?: boolean;
	/** The Desktop is being edited: a press selects the tile, Enter opens its menu, never the app. */
	editing?: boolean;
	/** Starts or ends editing, from the menu. Absent: no such row. */
	onEdit?: () => void;
	/** The Day 1 size: a big card or a big icon, sized to the window. Absent: the tile's own size. */
	day1?: Day1TileSize;
	/** Find's first match (Enter in the field opens it). */
	first?: boolean;
	/** A phone-sized window. */
	phone?: boolean;
	/** Once the tile has vanished on Remove: the removal sent to the server, so the view can close the gap at once and restore a refused tile. */
	onRemoved: (removal: Promise<void>) => void;
}

// =============================================================================
// MOTION
// =============================================================================

/**
 * Whether the person asked for less motion, read at each motion.
 *
 * @returns True under reduced motion.
 */
function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Pulls a removed tile's icon into a point (a slight twist as it shrinks and
 * fades) while its words fade, then calls `done` once. Reduced motion: a
 * plain fade. Without Web Animations: at once.
 *
 * @param root - The tile.
 * @param box - The icon's box.
 * @param done - Runs when it ends.
 */
function vanish(root: HTMLElement | null, box: HTMLElement | null, done: () => void): void {
	let fired = false;
	const timers: ReturnType<typeof setTimeout>[] = [];
	const end = (): void => {
		if (fired) return;
		fired = true;
		timers.forEach(clearTimeout);
		done();
	};
	if (!root || !box || typeof box.animate !== 'function') return end();
	const still = reducedMotion();
	const anim = still
		? box.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, easing: 'ease-out', fill: 'forwards' })
		: box.animate(
				[
					{ transform: 'scale(1) rotate(0deg)', opacity: 1, filter: 'blur(0px)' },
					{ transform: 'scale(1.06) rotate(-4deg)', opacity: 1, filter: 'blur(0px)', offset: 0.22 },
					{ transform: 'scale(0.04) rotate(38deg)', opacity: 0, filter: 'blur(1.5px)' },
				],
				{ duration: 400, easing: 'cubic-bezier(.55,0,.85,.35)', fill: 'forwards' },
			);
	root.querySelectorAll<HTMLElement>(`.${TILE.name}, .${TILE.desc}, .${TILE.need}, .${TILE.dots}`).forEach((el) => {
		if (typeof el.animate === 'function') el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: still ? 200 : 180, easing: 'ease-out', fill: 'forwards' });
	});
	anim.onfinish = end;
	anim.oncancel = end;
	timers.push(setTimeout(end, 600));
}

/** Nothing to listen to: a tile whose plan is fine reads no requests. */
const NO_SUBSCRIBE = (): (() => void) => () => {};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * One desktop app card: press to open; its dots (or a right-click) for its menu.
 */
export const DesktopAppCard: React.FC<DesktopAppCardProps> = ({
	app,
	onLaunch,
	adapter,
	status,
	allowRemove,
	resolveIcon,
	animStyle,
	arriving = false,
	tourDots = false,
	menuOpen,
	onMenu,
	look = 'cards',
	moveTo,
	gid,
	onPress,
	onKeyMove,
	cue = null,
	placeholder = false,
	editing = false,
	onEdit,
	day1,
	first = false,
	phone = false,
	onRemoved,
}) => {
	injectTileStyles();
	const rootRef = useRef<HTMLDivElement>(null);
	const boxRef = useRef<HTMLSpanElement>(null);
	const dotsRef = useRef<HTMLButtonElement>(null);
	const icon = resolveIcon ? resolveIcon(app) : app.icon;

	// The menu: one open at a time when the view keeps it; opened at the dots, or at the tile on a right-click
	const [ownOpen, setOwnOpen] = useState(false);
	const open = onMenu ? !!menuOpen : ownOpen;
	const setOpen = (next: boolean): void => (onMenu ? onMenu(next) : setOwnOpen(next));
	const [menuAt, setMenuAt] = useState<{ tile: boolean; byKey: boolean }>({ tile: false, byKey: false });
	const [infoOpen, setInfoOpen] = useState(false);
	const [vanishing, setVanishing] = useState(false);

	/**
	 * Opens the menu.
	 *
	 * @param tile - At the tile (a right-click or a key) rather than the dots.
	 * @param byKey - From the keyboard: focus moves to the first row.
	 */
	const openMenu = (tile: boolean, byKey: boolean): void => {
		setMenuAt({ tile, byKey });
		setOpen(true);
	};

	// Who put the tile here (its marks in the stored layout) and whether a Remove sticks. The marks
	// travel with the app when it moves, so the server's layout from the sign-in reply has them.
	const identity = useAuthUser();
	const rawLayout = identity?.desktopLayout;
	const layout = useMemo(() => readLayout(rawLayout), [rawLayout]);
	const by = useMemo(() => layout?.groups.flatMap((group) => group.apps).find((entry) => entry.id === app.id)?.by ?? [], [layout, app.id]);
	const org = identity?.organization;
	const names = fromNames(by, (id) => org?.teams?.find((team) => team.id === id)?.name, org?.name ?? '');
	const from = names.length > 0 ? `From ${listNames(names)}` : null;

	// What Remove does: take the tile off, or (where it cannot) cancel a held subscription
	const actions = tileActions(
		app,
		status,
		{ remove: typeof adapter.removeApp === 'function', unsubscribe: typeof adapter.unsubscribeApp === 'function' },
		allowRemove,
		removeSticks(layout, by),
	);

	// A paid app whose plan ended: dimmed, "Plan ended" under its name, and the way to renew it or ask for it
	const entry = { id: app.id, mode: app.mode, categories: app.categories, appStatus: status ?? app.appStatus, onDesktop: true };
	const lapsed = status === 'past_due' || awaitsSubscription(entry);
	const admin = isOrgAdminOf(identity);
	const asked = useSyncExternalStore(lapsed ? myRequests.subscribe : NO_SUBSCRIBE, () => (lapsed ? myRequests.get(app.id) : undefined));
	const canAsk = lapsed && needsAppRequest(entry, identity);
	const planLine = planStatus(lapsed, admin, canAsk, !!asked, status === 'past_due');

	// The icon's tone: ink for an app made inside the workspace (not public, or under its developer id)
	const [developerId, setDeveloperId] = useState('');
	useEffect(() => {
		if (typeof adapter.getDeveloperId !== 'function') return;
		let alive = true;
		const resolve = () => {
			void adapter.getDeveloperId!().then((id) => {
				if (alive) setDeveloperId(id);
			});
		};
		resolve();
		const off = adapter.onDeveloperIdChanged?.(resolve);
		return () => {
			alive = false;
			off?.();
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- the adapter is stable for the view's lifetime
	}, []);
	const tone = tileToneOf(app, developerId);

	// Share with...: the workspace (admins) and the teams the person may share it with. Which of them have it,
	// and on which version, is read when the menu opens; until then the layout's marks say which have it.
	const targets = useMemo<ShareTarget[]>(() => (canShare(app, identity) ? shareTargets(identity) : []), [app, identity]);
	const [shared, setShared] = useState<ShareState | null>(null);
	const sharable = targets.length > 0;
	useEffect(() => {
		if (!open || !sharable) return;
		let alive = true;
		const own = shareKind({ name: app.name, publisher: publisherOf(app), mode: app.mode }, org?.developerId || developerId) === 'own';
		void readShareState(app.id, own).then((state) => {
			if (alive && state) setShared(state);
		});
		return () => {
			alive = false;
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- read each time the menu opens
	}, [open, sharable, app.id]);
	const [box, setBox] = useState<{ target: ShareTarget; update?: { was: number; to: number } } | null>(null);
	// A list the person may update on an older version (the sign-in reply says which): "Update ready", after a plan that ended
	const upReady = app.updateReady;
	const upTarget = upReady ? targets.find((target) => target.audience === upReady.audience) : undefined;
	const statusLine = planLine ?? (upReady && upTarget ? updateStatus(upReady.to) : null);
	const pinOf = (target: ShareTarget): number | undefined => shared?.versions[target.audience];
	const hasIt = (target: ShareTarget): boolean => (shared ? pinOf(target) !== undefined : by.includes(target.everyone ? 'org' : `team:${target.id}`));
	// The first list on an older version than the newest
	const behind = shared?.newest ? targets.find((target) => (pinOf(target) ?? Infinity) < (shared.newest as number)) : undefined;
	const updateRow =
		behind && shared?.newest && statusLine?.kind !== 'update'
			? {
					label: `Update ${behind.name} to version ${shared.newest}`,
					run: () => setBox({ target: behind, update: { was: pinOf(behind) as number, to: shared.newest as number } }),
				}
			: null;

	/** Asks the workspace for the app; the toast says how it went. */
	const ask = (): void => {
		const workspace = org?.name ?? 'your workspace';
		myRequests.ask(app.id).then(
			() => showToast(`Request sent to ${workspace}.`),
			(err) => {
				console.log('[desktop] request failed:', err);
				showToast(err instanceof CommandException ? err.message : "Couldn't send the request. Try again.");
			},
		);
	};

	/** The fix for the tile's status: renew (an admin), ask (a member), or say when they asked. */
	const fix = (): void => {
		if (!statusLine) return;
		if (statusLine.kind === 'update') {
			if (upReady && upTarget) setBox({ target: upTarget, update: { was: upReady.from, to: upReady.to } });
		} else if (admin) {
			ConnectionManager.getInstance().emit('shell:subscribe', { app: checkoutAppOf({ ...entry, name: app.name }) } as never);
		} else if (asked) {
			showToast(`You requested this on ${dayOf(asked.createdAt)}.`);
		} else if (canAsk) {
			ask();
		}
	};

	/** Opens the app; a lapsed one offers its fix instead. */
	const launchOrFix = (): void => {
		if (lapsed) fix();
		else onLaunch(app.id);
	};

	/**
	 * Takes the tile off the Desktop at once: the icon is pulled into a point, then a toast says so. Focus,
	 * if it was on the tile or its menu, moves to the next tile (or the one before), else to the pencil.
	 * Where Remove would cancel a paid subscription, it asks first.
	 */
	const remove = (): void => {
		if (removeNeedsConfirm(actions)) {
			void showConfirmDialog(`Remove ${app.name}?`, `This also cancels the subscription to ${app.name}.`, 'Remove').then((ok) => {
				if (ok) adapter.unsubscribeApp!(app.id);
			});
			return;
		}
		if (!actions.remove || vanishing) return;
		const root = rootRef.current;
		const active = typeof document !== 'undefined' ? (document.activeElement as HTMLElement | null) : null;
		const hadFocus = !active || active === document.body || !!root?.contains(active) || !!active.closest?.('[role="menu"]');
		const tiles = root ? Array.from(document.querySelectorAll<HTMLElement>('[data-rr-desktop-tile]')) : [];
		const at = root ? tiles.indexOf(root) : -1;
		const near = at < 0 ? null : (tiles[at + 1] ?? tiles[at - 1] ?? null);
		setVanishing(true);
		vanish(root, boxRef.current, () => {
			const removal = settleWrite(adapter.removeApp?.bind(adapter), app.id);
			onRemoved(removal);
			showToast(removedLine(app.name, names));
			// The single toast swaps to the failure when the removal is refused
			removal.catch((err) => {
				console.log(`[desktop] desktop_remove ${app.id} failed:`, err);
				showToast(`Couldn't remove ${app.name}. Try again.`);
			});
			if (!hadFocus) return;
			const to = near?.querySelector<HTMLElement>(`.${TILE.hit}`) ?? document.querySelector<HTMLElement>('.rr-dk-edit');
			to?.focus();
		});
	};

	// The look: Details or Icons, at the Day 1 size when given
	const icons = day1 ? day1.look === 'icons' : look === 'icons';
	const day1Cards = day1?.look === 'cards' ? day1 : null;
	const iconSize = day1 ? day1.icon : phone ? 60 : 64;
	const classes: string[] = [TILE.root, icons ? TILE_IS.icons : TILE_IS.cards];
	if (day1) classes.push(TILE_IS.day1);
	if (editing) classes.push(TILE_IS.editing);
	if (first) classes.push(TILE_IS.first);
	if (open) classes.push(TILE_IS.menu);
	if (tourDots) classes.push(TILE_IS.tour);
	if (cue === 'pressing') classes.push(TILE_IS.pressing);
	if (cue === 'held') classes.push(TILE_IS.held);
	if (placeholder) classes.push(TILE_IS.placeholder);
	if (vanishing) classes.push(TILE_IS.vanishing);
	const nameStyle: CSSProperties | undefined = day1Cards
		? day1Cards.name === 'title'
			? { fontSize: 24, fontWeight: 800, lineHeight: 1.2, letterSpacing: -0.4 }
			: { fontSize: 18, fontWeight: 700, lineHeight: 1.3, letterSpacing: -0.3 }
		: undefined;

	// Edit mode: the icon's own swing, its phase pinned to the page's clock when editing starts
	const swing = useMemo(() => swingOf(app.id), [app.id]);
	const swingDelay = useMemo(() => (editing ? swing.phase - pageSeconds() : 0), [editing, swing]);
	const swingVars = editing ? ({ '--jd': `${swing.period.toFixed(3)}s`, '--jp': `${swingDelay.toFixed(3)}s`, '--jb': `${(-swing.phase / 2).toFixed(3)}s` } as CSSProperties) : null;

	// The minus at the icon's top left while editing: Remove from my Desktop, at once
	const minus = editing && actions.any && (
		<button
			type="button"
			className={TILE.minus}
			aria-label={`Remove ${app.name} from my Desktop`}
			title="Remove from my Desktop"
			onClick={(e) => {
				e.stopPropagation();
				remove();
			}}
		>
			<Minus size={14} aria-hidden="true" />
		</button>
	);

	const tileIcon = <TileIcon size={iconSize} src={icon} tone={tone} agent={isAgent(app)} dim={lapsed} />;
	const dots = (
		<button
			ref={dotsRef}
			type="button"
			className={TILE.dots}
			aria-haspopup="menu"
			aria-expanded={open && !menuAt.tile}
			aria-label={`More for ${app.name}`}
			data-rr-tile-dots=""
			onClick={(e) => {
				e.stopPropagation();
				if (open) setOpen(false);
				else openMenu(false, e.detail === 0);
			}}
		>
			<MoreHorizontal size={14} aria-hidden="true" />
		</button>
	);
	const statusEl = <TileStatus appName={app.name} status={statusLine} onAct={fix} flipKey={`status:${app.id}`} />;
	const description = app.description?.trim() ?? '';

	return (
		<div
			ref={rootRef}
			className={classes.join(' ')}
			data-rr-desktop-tile={app.id}
			data-flip-key={`tile:${app.id}`}
			data-flip-kind="lt"
			data-rr-arriving={arriving ? '' : undefined}
			data-rr-gid={gid}
			onPointerDown={onPress}
			onContextMenu={(e) => {
				if ((e.target as Element).closest?.('input')) return;
				e.preventDefault();
				if (!open) openMenu(true, e.button !== 2);
			}}
			style={{
				...(day1Cards ? { padding: `${day1Cards.pad}px 48px ${day1Cards.pad}px ${day1Cards.pad}px` } : null),
				...animStyle,
				...swingVars,
			}}
		>
			<button
				type="button"
				className={TILE.hit}
				aria-label={statusLine ? `${app.name}, ${statusLine.words}` : app.name}
				aria-haspopup={editing ? 'menu' : undefined}
				aria-expanded={editing ? open && menuAt.tile : undefined}
				aria-keyshortcuts={onKeyMove ? 'Alt+ArrowLeft Alt+ArrowRight Alt+ArrowUp Alt+ArrowDown' : undefined}
				onKeyDown={(e) => {
					if (!onKeyMove || !e.altKey || e.metaKey || e.ctrlKey) return;
					if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
					e.preventDefault();
					onKeyMove(e.key);
				}}
				onClick={(e) => {
					if (editing) {
						// While editing a press selects the tile; Enter or Space opens its menu, never the app
						if (e.detail === 0) openMenu(true, true);
						else e.currentTarget.focus();
						return;
					}
					launchOrFix();
				}}
			/>

			{icons ? (
				<>
					<span ref={boxRef} className={TILE.box} data-flip-key={`icon:${app.id}`} data-flip-kind="box">
						{tileIcon}
						{minus}
						{dots}
					</span>
					<span className={TILE.name} data-flip-key={`name:${app.id}`} data-flip-kind="mid">
						{app.name}
					</span>
					{statusEl}
				</>
			) : (
				<>
					<span ref={boxRef} className={TILE.box} data-flip-key={`icon:${app.id}`} data-flip-kind="box">
						{tileIcon}
						{minus}
					</span>
					<span className={TILE.words} style={day1Cards ? { marginLeft: day1Cards.pad + 4 } : undefined}>
						<span className={TILE.name} style={nameStyle} data-flip-key={`name:${app.id}`} data-flip-kind="mid">
							{app.name}
						</span>
						<span className={TILE.desc} title={description || undefined} aria-hidden={description ? undefined : true} data-flip-key={`desc:${app.id}`} data-flip-kind="mid">
							{description}
						</span>
						{statusEl}
					</span>
					{dots}
				</>
			)}

			<TileMenu
				anchorRef={menuAt.tile ? rootRef : dotsRef}
				open={open}
				byKey={menuAt.byKey}
				onClose={() => setOpen(false)}
				appName={app.name}
				from={from}
				fix={statusLine?.menu ? { label: statusLine.menu, run: fix } : null}
				onOpen={launchOrFix}
				onInfo={() => setInfoOpen(true)}
				move={moveTo}
				share={
					sharable
						? {
								targets: targets.map((target) => ({ id: target.id, name: target.name, everyone: target.everyone, isDefault: target.isDefault, has: hasIt(target) })),
								onPick: (id) => {
									const target = targets.find((t) => t.id === id);
									if (target) setBox({ target });
								},
							}
						: undefined
				}
				update={updateRow}
				editing={editing}
				onEdit={onEdit}
				onRemove={actions.any ? remove : undefined}
			/>

			{infoOpen && (
				<TileInfo
					app={app}
					icon={icon}
					tone={tone}
					dim={lapsed}
					from={names}
					fromWorkspace={names.length === 1 && by.includes('org') && !by.some((mark) => mark.startsWith('team:'))}
					primary={
						lapsed && admin ? (
							<button type="button" className={INFO_BUTTON_INK} onClick={fix}>
								{planLine?.menu}
							</button>
						) : canAsk && asked ? (
							<>
								<span style={{ textAlign: 'center', color: 'var(--rr-text-secondary)' }}>{requestedLabel(asked.createdAt)}</span>
								<button type="button" className={INFO_BUTTON} onClick={() => void myRequests.cancel(app.id)}>
									Cancel request
								</button>
							</>
						) : canAsk ? (
							<button type="button" className={INFO_BUTTON_INK} onClick={ask}>
								Request permission
							</button>
						) : (
							<button
								type="button"
								className={INFO_BUTTON_INK}
								disabled={lapsed}
								onClick={() => {
									setInfoOpen(false);
									onLaunch(app.id);
								}}
							>
								Open
							</button>
						)
					}
					onRemove={
						actions.any
							? () => {
									setInfoOpen(false);
									remove();
								}
							: undefined
					}
					adapter={adapter}
					onLaunch={lapsed ? undefined : () => onLaunch(app.id)}
					onClose={() => setInfoOpen(false)}
				/>
			)}

			{box && (
				<ShareConfirm
					app={{ id: app.id, name: app.name, icon, publisher: (app as { publisher?: string }).publisher, mode: app.mode, registryVersion: app.registryVersion }}
					tone={tone}
					target={box.target}
					update={box.update}
					onDesktop
					onClose={() => setBox(null)}
				/>
			)}
		</div>
	);
};
