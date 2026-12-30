// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * PlanPicker -- shared plan card grid with interval toggle.
 *
 * Renders subscription plans as side-by-side cards grouped by billing
 * interval (Monthly / Annual).  Plans with a ``metadata.action`` field
 * render as non-selectable cards with a CTA link/button instead of a
 * radio selection.  Plans with ``interval === 'one_time'`` or no interval
 * are always visible regardless of the toggle.
 *
 * Top-up packs (``metadata.kind === 'topup'``) are excluded -- they are
 * shown on the billing dashboard instead.
 *
 * ``PlanRows``, beside it, draws RocketRide's own plans as one row each
 * instead (the checkout and Change plan).
 *
 * Used by:
 *   - **CheckoutModal** -- passes ``selectedPlan`` / ``onSelectPlan``
 *     and a "Continue" button via the ``footer`` slot.
 *   - **PricingPage** -- display-only, no selection or footer needed.
 */

import React, { useState, useMemo, useCallback, useEffect, useId, type CSSProperties } from 'react';
import type { CheckoutPlan, PlanAction } from './types';
import { planTrialDays, trialHeadline, trialTerms } from './trial';
import { StatusBadge } from '../../components/status-badge/StatusBadge';
import { injectCheckoutStyles } from './checkoutStyles';
import { formatCount } from '../account/components/billingReads';
import { PLATFORM_APP_ID } from '../billing/platform';

// =============================================================================
// HELPERS
// =============================================================================

/** Extract the action descriptor from plan metadata, if present. */
function planAction(plan: CheckoutPlan): PlanAction | null {
	return (plan.metadata?.action as PlanAction) ?? null;
}

/** Extract the sort order from plan metadata, defaulting to 500. */
function planOrder(plan: CheckoutPlan): number {
	try { const n = parseInt(plan.metadata?.order, 10); return Number.isFinite(n) ? n : 500; } catch { return 500; }
}

/** Extract description lines from plan metadata. */
function planDescription(plan: CheckoutPlan): string[] | null {
	const d = plan.metadata?.description;
	if (Array.isArray(d)) return d;
	return null;
}

/**
 * Find the same tier at the other recurring interval (month <-> year), whose feature
 * list a uniform-height card also reserves room for. One-time and interval-less plans
 * don't toggle, so they have no twin.
 */
function findTwinPlan(plans: CheckoutPlan[], plan: CheckoutPlan): CheckoutPlan | null {
	if (plan.interval !== 'month' && plan.interval !== 'year') return null;
	let twinInterval: CheckoutPlan['interval'] = 'month';
	if (plan.interval === 'month') twinInterval = 'year';
	return plans.find((p) => p.nickname === plan.nickname && p.interval === twinInterval && !planAction(p)) ?? null;
}

/**
 * Formats cents as a price: "$2,750", "$21.75". No cents on a whole amount.
 *
 * @param cents - The amount in the smallest currency unit.
 * @param currency - ISO currency code; anything but EUR shows a dollar sign.
 * @returns The price.
 */
export function formatPrice(cents: number, currency?: string | null): string {
	const amount = cents / 100;
	const digits = amount === Math.floor(amount) ? 0 : 2;
	const symbol = currency?.toUpperCase() === 'EUR' ? '\u20AC' : '$';
	return `${symbol}${amount.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

/** Format amountCents as a display price string, respecting metadata.displayAmount override. */
export function planAmount(plan: CheckoutPlan): string {
	return plan.metadata?.displayAmount || formatPrice(plan.amountCents || 0, plan.currency);
}

/**
 * The tokens a plan gives each month (`credits.recurring.tokens`).
 *
 * @param plan - The plan.
 * @returns The token count, or null when the plan does not say.
 */
export function planTokens(plan: CheckoutPlan | null | undefined): number | null {
	const tokens = plan?.metadata?.credits?.recurring?.tokens;
	return typeof tokens === 'number' ? tokens : null;
}

/**
 * Whether plans are drawn as rows ({@link PlanRows}): RocketRide's own plans,
 * when every one is monthly or yearly, gives tokens each month, and has no
 * trial or link of its own. A row has no room for more, so any other plans
 * keep their cards.
 *
 * @param appId - The app that sells the plans.
 * @param plans - The plans.
 * @returns True for rows.
 */
export function plansFitRows(appId: string | undefined, plans: CheckoutPlan[]): boolean {
	return appId === PLATFORM_APP_ID && plans.length > 0 && plans.every((p) => (p.interval === 'month' || p.interval === 'year') && planTokens(p) !== null && !planAction(p) && planTrialDays(p) === 0);
}

/**
 * The billing period a picker opens on: the preferred one when a plan is sold
 * at it, else the one that is.
 *
 * @param plans - The plans.
 * @param preferred - The period wanted.
 * @returns The period.
 */
export function startInterval(plans: CheckoutPlan[], preferred: 'month' | 'year'): 'month' | 'year' {
	const other = preferred === 'month' ? 'year' : 'month';
	const sold = (interval: string): boolean => plans.some((p) => p.interval === interval);
	return !sold(preferred) && sold(other) ? other : preferred;
}

/**
 * How many monthly prices a year costs, when it is the same whole number
 * below 12 for every tier; else null, so the offer is said only while true.
 *
 * @param plans - The plans at both periods.
 * @returns The number of months paid for, or null.
 */
function yearlyMonths(plans: CheckoutPlan[]): number | null {
	const months = plans.filter((p) => p.interval === 'month').map((p) => (findTwinPlan(plans, p)?.amountCents ?? 0) / p.amountCents);
	const [first] = months;
	return Number.isInteger(first) && first > 0 && first < 12 && months.every((n) => n === first) ? first : null;
}

/**
 * Format a plan's price for display in the picker card.
 *
 * Mirrors {@link planAmount} exactly, except annual plans
 * (``interval === 'year'``) are shown as a monthly-equivalent amount
 * (yearly cents divided by 12).  The actual purchase is unaffected --
 * checkout still uses the plan's annual ``stripePriceId`` and Stripe
 * charges the full annual total.  A ``metadata.displayAmount`` override
 * is returned verbatim, with no division.
 *
 * @param plan - The plan to format.
 * @returns A display price string (e.g. ``$20`` for a ``$240/yr`` plan).
 */
export function planDisplayAmount(plan: CheckoutPlan): string {
	const display = plan.metadata?.displayAmount;
	if (display) return display;
	const cents = (plan.amountCents || 0) / (plan.interval === 'year' ? 12 : 1);
	const amount = cents / 100;
	const symbol = (plan as any).currency?.toUpperCase() === 'EUR' ? '\u20AC' : '$';
	// Round up to whole dollars \u2014 the picker shows no cents.
	return `${symbol}${Math.ceil(amount)}`;
}

/** Label describing the billing cadence for a plan card, or null when none applies. */
function planIntervalLabel(plan: CheckoutPlan): string | null {
	if (!plan.interval || plan.interval === 'one_time') return null;
	if (plan.interval === 'year') return 'per month, billed annually';
	return 'per month';
}

/**
 * Builds the href for a plan action (link URL or mailto: URI).
 *
 * @param action - The plan action descriptor.
 * @returns A navigable URL string.
 */
function actionHref(action: PlanAction): string {
	if (action.type === 'mailto') {
		const subject = action.subject ? `?subject=${encodeURIComponent(action.subject)}` : '';
		return `mailto:${action.url}${subject}`;
	}
	return action.url;
}

/**
 * Default handler for action plan clicks -- opens link in new tab or mailto.
 *
 * @param _plan  - The plan that was clicked (unused, kept for signature).
 * @param action - The action descriptor with type and url.
 */
function defaultActionClick(_plan: CheckoutPlan, action: PlanAction): void {
	const href = actionHref(action);
	if (action.type === 'link') {
		window.open(href, '_blank', 'noopener,noreferrer');
	} else {
		window.location.href = href;
	}
}

/** True when an action link points at GitHub (drives the GitHub glyph on the CTA). */
function isGithubAction(action: PlanAction | null): boolean {
	return !!action && action.type === 'link' && /github\.com/i.test(action.url);
}

/** Inline GitHub mark, shown on action links that point at github.com. */
const GitHubMark: React.FC = () => (
	<svg width={13} height={13} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true" style={{ flexShrink: 0 }}>
		<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.65 7.65 0 0 1 2-.27c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
	</svg>
);

// =============================================================================
// STYLES
// =============================================================================

// The rest of the look is in checkoutStyles (classes rr-co-*); only what is
// computed per render stays inline.
const S = {
	// Columns: side by side for one or two plans, wrapping for more.
	planGrid: (count: number): CSSProperties => ({
		gridTemplateColumns: count <= 2
			? `repeat(${count}, 1fr)`
			: `repeat(auto-fit, minmax(150px, 1fr))`,
	}),

	// Panorama mode: the shared image is one wide strip and each card crops its
	// own horizontal segment. Setting the element's aspect-ratio to (strip
	// aspect / card count) makes the covered crop exactly 1/count of the strip
	// wide, and object-position i/(count-1) then tiles the segments edge to
	// edge — card i shows exactly [i/count, (i+1)/count] of the artwork.
	cardImageSlice: (aspect: number, index: number, count: number): CSSProperties => ({
		display: 'block',
		width: '100%',
		aspectRatio: String(aspect / count),
		objectFit: 'cover' as const,
		objectPosition: `${count > 1 ? (index / (count - 1)) * 100 : 50}% 50%`,
	}),
};

// =============================================================================
// PROPS
// =============================================================================

/**
 * Props for the PlanPicker component.
 */
export interface PlanPickerProps {
	/** Plans to display. Plans with ``metadata.action`` render as non-selectable CTA cards. */
	plans: CheckoutPlan[];

	/** True while plans are loading -- shows a placeholder. */
	loading?: boolean;

	/** Currently selected checkout-able plan (controlled). */
	selectedPlan?: CheckoutPlan | null;

	/** Called when the user selects a billable plan. Not called for action plans. */
	onSelectPlan?: (plan: CheckoutPlan) => void;

	/** Called when the user clicks an action plan's CTA. Defaults to opening the link/mailto natively. */
	onActionClick?: (plan: CheckoutPlan, action: PlanAction) => void;

	/**
	 * When provided, each billable plan card renders a primary CTA button
	 * (labelled by ``ctaLabel``) that calls this with the plan. The caller
	 * owns what the click does (e.g. start checkout, or prompt sign-up first).
	 * When omitted, billable cards have no CTA button — selection is via the
	 * card click / ``onSelectPlan`` (the CheckoutModal flow).
	 */
	onPlanCta?: (plan: CheckoutPlan) => void;

	/** Label for the per-card billable CTA. Default: ``'Get started'``. Only used with ``onPlanCta``. */
	ctaLabel?: string;

	/**
	 * Optional per-plan CTA overrides, keyed by ``stripePriceId``. Lets a host
	 * app render context-aware labels (e.g. "Selected", "Upgrade", "Switch
	 * plan") and disable a card's CTA — without baking any subscription logic
	 * into shared (this component ships in the VS Code extension too). A plan
	 * with no entry falls back to ``ctaLabel``. Only used with ``onPlanCta``.
	 */
	ctaConfig?: Record<string, { label?: string; disabled?: boolean }>;

	/**
	 * Stripe price ID of the user's current plan, in card-selection mode
	 * (``onSelectPlan``). The matching card shows a "Current" badge and is made
	 * non-selectable. The host owns what "current" means — no subscription logic
	 * lives here. Used by the upgrade flow.
	 */
	currentPriceId?: string;

	/** Content rendered below the plan cards (e.g. a "Continue" button). */
	footer?: React.ReactNode;

	/** Default interval on first render. Default: ``'month'``. */
	defaultInterval?: 'month' | 'year';

	/**
	 * When true, ensures a billable plan is always selected: on mount (and
	 * whenever the visible plans change) the lowest-order billable plan at the
	 * current interval is selected if the current selection is absent or not
	 * visible. Requires ``onSelectPlan``. Default: ``false`` (caller-controlled
	 * selection, e.g. the upgrade/top-up modals).
	 */
	autoSelectDefault?: boolean;

	/**
	 * Optional decorative image rendered inside each plan card, directly under
	 * the card header and above the feature list. When omitted, no image is
	 * rendered (the default — keeps the checkout modal unchanged). Host apps
	 * (e.g. the pricing page) pass a themed asset URL here.
	 */
	cardImageSrc?: string;

	/**
	 * Aspect ratio (width / height) of the ``cardImageSrc`` asset. When set,
	 * the image is treated as a single wide panorama sliced across the visible
	 * cards: card *i* of *n* shows the *i*-th horizontal segment of the strip,
	 * so the artwork reads continuously across the card row. When omitted, the
	 * image renders whole in every card (the original behavior).
	 */
	cardImageAspect?: number;

	/**
	 * When true, each billable card also lays out its tier's feature list from
	 * the other interval, hidden, in the same space, so it reserves the taller of
	 * its Monthly and Annual lists as wrapped at the card's real width. Because
	 * the grid stretches cards to equal height, card height holds across the
	 * Monthly/Annual toggle (when both intervals show the same tiers), even
	 * though the annual tiers carry extra bonus lines. Default ``false``
	 * (checkout/upgrade modals render their natural height).
	 */
	uniformCardHeight?: boolean;

	/**
	 * Overrides the feature-line font size (in px). Default undefined → the base
	 * 11px (checkout/upgrade modals). The pricing page passes a larger value for
	 * bigger bullets. Lines wrap in a card too narrow for them.
	 */
	featureFontSize?: number;
}

// =============================================================================
// CHOICE
// =============================================================================

/**
 * What the cards and the rows share: the billing period shown, the plans at
 * it in order, the default selection, and the period switch.
 *
 * @param options - The picker's props of the same names; `busy` stops the default selection.
 * @returns The period, whether it can be switched, the plans at it, and the switch.
 */
function usePlanChoice({ plans, selectedPlan, onSelectPlan, defaultInterval, autoSelectDefault, busy = false }: { plans: CheckoutPlan[]; selectedPlan: CheckoutPlan | null; onSelectPlan?: (plan: CheckoutPlan) => void; defaultInterval: 'month' | 'year'; autoSelectDefault: boolean; busy?: boolean }): { interval: 'month' | 'year'; showToggle: boolean; visiblePlans: CheckoutPlan[]; handleToggle: (next: 'month' | 'year') => void } {
	// ── Internal interval state ──────────────────────────────────────────
	// Worked out on each render from the period last chosen, so plans that load later, or a new
	// array of the same plans, never hide the selection
	const [chosen, setChosen] = useState<'month' | 'year'>(defaultInterval);
	const interval = startInterval(plans, chosen);

	// ── Derived data ─────────────────────────────────────────────────────

	// Show toggle only when a non-action nickname appears at BOTH month and year.
	const showToggle = useMemo(() => {
		const byNickname = new Map<string, Set<string>>();
		for (const p of plans) {
			if (planAction(p)) continue;
			if (p.interval !== 'month' && p.interval !== 'year') continue;
			const set = byNickname.get(p.nickname) ?? new Set();
			set.add(p.interval);
			byNickname.set(p.nickname, set);
		}
		for (const intervals of byNickname.values()) {
			if (intervals.size > 1) return true;
		}
		return false;
	}, [plans]);

	// Plans visible at the current interval, sorted by order ascending.
	const visiblePlans = useMemo(() => {
		const filtered = showToggle
			? plans.filter((p) => !p.interval || p.interval === 'one_time' || p.interval === interval)
			: plans;
		return [...filtered].sort((a, b) => planOrder(a) - planOrder(b));
	}, [plans, interval, showToggle]);

	// The lowest-order billable plan visible at the current interval -- the
	// "Starter" default. ``visiblePlans`` is already sorted by order ascending.
	const defaultPlan = useMemo(
		() => visiblePlans.find((p) => !planAction(p)) ?? null,
		[visiblePlans]
	);

	// ── Default selection ─────────────────────────────────────────────────

	// When ``autoSelectDefault`` is set, guarantee a billable plan is selected
	// and that it is visible at the current interval. Covers initial mount and
	// any case where the previous selection is no longer shown (e.g. after an
	// interval toggle that has no matching tier). Keeps the selection visually
	// indicated so the user is never charged for an unshown plan.
	useEffect(() => {
		if (!autoSelectDefault || !onSelectPlan || busy) return;
		const stillVisible =
			selectedPlan && visiblePlans.some((p) => p.stripePriceId === selectedPlan.stripePriceId && !planAction(p));
		if (!stillVisible && defaultPlan) {
			onSelectPlan(defaultPlan);
		}
	}, [autoSelectDefault, onSelectPlan, busy, selectedPlan, visiblePlans, defaultPlan]);

	// ── Handlers ─────────────────────────────────────────────────────────

	/** Switch interval and try to keep the same tier selected. */
	const handleToggle = useCallback(
		(newInterval: 'month' | 'year') => {
			setChosen(newInterval);

			if (!onSelectPlan) return;

			// Persist the last selection across the toggle: keep the same tier
			// (match by nickname) at the new interval when it exists.
			if (selectedPlan && !planAction(selectedPlan)) {
				const sameTier = plans.find(
					(p) => p.nickname === selectedPlan.nickname && p.interval === newInterval && !planAction(p)
				);
				if (sameTier) {
					onSelectPlan(sameTier);
					return;
				}
			}

			// Otherwise, when this picker owns the default selection, fall back to
			// the lowest-order (Starter) billable plan at the new interval. For
			// caller-controlled pickers (no auto-default) leave the selection
			// untouched so an intentional "nothing selected" state is preserved.
			if (!autoSelectDefault) return;
			const fallback = plans
				.filter((p) => p.interval === newInterval && !planAction(p))
				.sort((a, b) => planOrder(a) - planOrder(b))[0];
			if (fallback) onSelectPlan(fallback);
		},
		[plans, selectedPlan, onSelectPlan, autoSelectDefault]
	);

	return { interval, showToggle, visiblePlans, handleToggle };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Shared plan card grid with interval toggle.
 *
 * Renders plans as side-by-side cards. Manages the Monthly/Annual toggle
 * internally. Action plans (Free, Enterprise) always show; billable plans
 * are filtered by the selected interval.
 */
export const PlanPicker: React.FC<PlanPickerProps> = ({
	plans,
	loading = false,
	selectedPlan = null,
	onSelectPlan,
	onActionClick = defaultActionClick,
	onPlanCta,
	ctaLabel = 'Get started',
	ctaConfig,
	currentPriceId,
	footer,
	defaultInterval = 'month',
	autoSelectDefault = false,
	cardImageSrc,
	cardImageAspect,
	uniformCardHeight = false,
	featureFontSize,
}) => {
	const { interval, showToggle, visiblePlans, handleToggle } = usePlanChoice({ plans, selectedPlan, onSelectPlan, defaultInterval, autoSelectDefault });

	// ── Render ───────────────────────────────────────────────────────────

	injectCheckoutStyles();

	// Loading state
	if (loading) {
		return <p className="rr-co-status">Loading plans&hellip;</p>;
	}

	// Empty state
	if (plans.length === 0) {
		return <p className="rr-co-status">No plans available.</p>;
	}

	const featureLineStyle: CSSProperties | undefined = featureFontSize ? { fontSize: featureFontSize } : undefined;
	const renderFeatureLine = (line: string, i: number, check = true) => {
		return (
			<div key={i} className="rr-co-feat" style={featureLineStyle}>
				{check && <span className="rr-co-feat-check">&#10003;</span>}
				<span className="rr-co-feat-text">{line}</span>
			</div>
		);
	};

	return (
		<div>
			{/* Interval toggle */}
			{showToggle && (
				<div className="rr-co-seg-row">
					<div className="rr-co-seg">
						<button type="button" className={interval === 'month' ? 'is-on' : undefined} onClick={() => handleToggle('month')}>
							Monthly
						</button>
						<button type="button" className={interval === 'year' ? 'is-on' : undefined} onClick={() => handleToggle('year')}>
							Annual
						</button>
					</div>
				</div>
			)}

			{/* Plan cards grid. Only a radiogroup when cards are selectable
			    (modal); on display-only pages it's a plain container. */}
			<div
				className="rr-co-grid"
				style={S.planGrid(visiblePlans.length)}
				role={onSelectPlan ? 'radiogroup' : undefined}
				aria-label={onSelectPlan ? 'Subscription plans' : undefined}
			>
				{visiblePlans.map((plan, planIdx) => {
					const action = planAction(plan);
					const isAction = !!action;
					const selected = !isAction && selectedPlan?.stripePriceId === plan.stripePriceId;
					const isCurrent = !isAction && !!currentPriceId && plan.stripePriceId === currentPriceId;
					const cta = isAction ? undefined : ctaConfig?.[plan.stripePriceId];
					const ctaDisabled = cta?.disabled ?? false;
					// A token pack is one amount at one price: plain lines, without its name again
					const isTokenPack = plan.metadata?.kind === 'topup';
					const desc = planDescription(plan)?.filter((line) => !isTokenPack || line !== plan.nickname);
					const hasFeatureBlock = (desc?.length ?? 0) > 0 || uniformCardHeight;
					// The other interval's list, which a uniform-height card also reserves room for.
					let twinDesc: string[] | null = null;
					if (uniformCardHeight && !isAction) {
						const twin = findTwinPlan(plans, plan);
						if (twin) twinDesc = planDescription(twin);
					}
					// Whole-card selection only applies when a selection handler is
					// wired (the checkout/upgrade modals). On display-only pages
					// (pricing) the card is static — the CTA button is the action —
					// so drop the pointer, radio role, focusability and click handlers.
					// The current plan is never selectable (you can't "switch" to it).
					const interactive = !isAction && !!onSelectPlan && !isCurrent;

					return (
						<div
							// When a card image is shown (home-ui pricing page), key by tier
							// (nickname) so the SAME card node persists across the Monthly/Annual
							// toggle — otherwise the per-interval price IDs change the key, the
							// card remounts, and its <img> reloads (a visible flash). Without an
							// image (checkout/upgrade modals) keep the original price-ID key so
							// those consumers are unaffected.
							key={cardImageSrc ? (plan.nickname || plan.stripePriceId || plan.id) : (plan.stripePriceId || plan.id)}
							className={`rr-co-card${selected ? ' is-on' : ''}${interactive ? ' is-pick' : ''}`}
							onClick={interactive ? () => onSelectPlan!(plan) : undefined}
							onKeyDown={
								interactive
									? (e) => {
										if (e.key === 'Enter' || e.key === ' ') {
											e.preventDefault();
											onSelectPlan!(plan);
										}
									}
									: undefined
							}
							role={interactive ? 'radio' : undefined}
							tabIndex={interactive ? 0 : undefined}
							aria-checked={interactive ? selected : undefined}
						>
							{/* Card header: tier name, price, interval */}
							<div className="rr-co-card-head">
								{isCurrent && <div className="rr-co-current">Current plan</div>}
								<div className="rr-co-tier">{plan.nickname}</div>
								<div className="rr-co-price">{planDisplayAmount(plan)}</div>
								{planIntervalLabel(plan) ? (
									<div className="rr-co-interval">{planIntervalLabel(plan)}</div>
								) : cardImageSrc ? (
									<div className="rr-co-interval" aria-hidden="true">&#160;</div>
								) : null}
								{/* A free trial, plainly: its length, the price after, the card, the way out */}
								{planTrialDays(plan) > 0 && (
									<div className="rr-co-card-trial">
										<StatusBadge variant="info">{trialHeadline(planTrialDays(plan))}</StatusBadge>
										<div className="rr-co-card-trial-terms">{trialTerms(`${planAmount(plan)}${plan.interval === 'month' ? '/mo' : plan.interval === 'year' ? '/yr' : ''}`)}</div>
									</div>
								)}
							</div>

							{/* Optional decorative image (host-supplied) */}
							{cardImageSrc && (
								<img
									src={cardImageSrc}
									alt=""
									aria-hidden="true"
									className={cardImageAspect ? undefined : 'rr-co-card-img'}
									style={cardImageAspect ? S.cardImageSlice(cardImageAspect, planIdx, visiblePlans.length) : undefined}
								/>
							)}

							{/* Feature description lines. In uniform-height mode the twin's
							    list sits hidden in the same grid cell (see ``cardFeatures``),
							    and the block is always rendered so it fills the card and
							    keeps the CTA at the bottom. */}
							{hasFeatureBlock && (
								<div className="rr-co-feats">
									<div className="rr-co-feat-list">{(desc ?? []).map((line, i) => renderFeatureLine(line, i, !isTokenPack))}</div>
									{twinDesc && (
										<div className="rr-co-feat-list is-twin" aria-hidden="true">
											{twinDesc.map((line, i) => renderFeatureLine(line, i))}
										</div>
									)}
								</div>
							)}

							{/* Action button for link/mailto plans (Free, Enterprise) */}
							{action && (
								<a
									href={actionHref(action)}
									target={action.type === 'link' ? '_blank' : undefined}
									rel={action.type === 'link' ? 'noopener noreferrer' : undefined}
									className={isGithubAction(action) ? 'rr-co-action is-mark' : 'rr-co-action'}
									onClick={(e) => {
										e.stopPropagation();
										e.preventDefault();
										onActionClick(plan, action);
									}}
								>
									{action.label}
									{isGithubAction(action) && <GitHubMark />}
								</a>
							)}

							{/* Primary CTA for billable plans (opt-in via onPlanCta). A host
							    may override label/disabled per plan via ctaConfig (e.g.
							    "Selected" on the user's current tier). */}
							{!isAction && onPlanCta && (
								<button
									type="button"
									disabled={ctaDisabled}
									className="rr-co-cta"
									onClick={(e) => {
										e.stopPropagation();
										if (!ctaDisabled) onPlanCta(plan);
									}}
								>
									{cta?.label ?? ctaLabel}
								</button>
							)}
						</div>
					);
				})}
			</div>

			{/* Footer slot (e.g. "Continue" button) */}
			{footer}
		</div>
	);
};

// =============================================================================
// ROWS
// =============================================================================

/** Props for {@link PlanRows}. */
export interface PlanRowsProps {
	/** Plans to display ({@link plansFitRows}). */
	plans: CheckoutPlan[];
	/** True while plans are loading. */
	loading?: boolean;
	/** The selected plan (controlled). */
	selectedPlan: CheckoutPlan | null;
	/** Called when a plan is chosen, by its row or by the period switch. */
	onSelectPlan: (plan: CheckoutPlan) => void;
	/** Stripe price ID of the plan held now: its row says so, and can still be chosen. */
	currentPriceId?: string;
	/** The period it opens on (default monthly). */
	defaultInterval?: 'month' | 'year';
	/** True to keep a plan selected, as the cards do. */
	autoSelectDefault?: boolean;
	/** True while the choice is being acted on: nothing can be changed, and a line runs along the chosen row. */
	busy?: boolean;
	/** A sentence above the rows. */
	intro?: string | null;
	/** What the chosen plan will do and cost, below the rows. */
	consequence?: string | null;
	/** Content below that. */
	footer?: React.ReactNode;
}

/**
 * RocketRide's own plans, one row each: the plan, its tokens and its price,
 * with one line below that says what choosing the selected row does.
 *
 * @param props - {@link PlanRowsProps}.
 * @returns The rows.
 */
export const PlanRows: React.FC<PlanRowsProps> = ({ plans, loading = false, selectedPlan, onSelectPlan, currentPriceId, defaultInterval = 'month', autoSelectDefault = false, busy = false, intro, consequence, footer }) => {
	const { interval, showToggle, visiblePlans, handleToggle } = usePlanChoice({ plans, selectedPlan, onSelectPlan, defaultInterval, autoSelectDefault, busy });
	const group = useId();
	injectCheckoutStyles();

	if (loading) return <p className="rr-co-status">Loading plans&hellip;</p>;
	if (plans.length === 0) return <p className="rr-co-status">No plans available.</p>;

	const current = plans.find((p) => p.stripePriceId === currentPriceId);
	const months = yearlyMonths(plans);
	const period = (value: 'month' | 'year', label: string): React.ReactElement => (
		<button type="button" className={interval === value ? 'is-on' : undefined} aria-pressed={interval === value} disabled={busy} onClick={() => handleToggle(value)}>
			{label}
		</button>
	);

	return (
		<div className={busy ? 'rr-co-rows is-buying' : 'rr-co-rows'} aria-busy={busy}>
			{intro && <p className="rr-co-note">{intro}</p>}
			{showToggle && (
				<div className="rr-co-rows-bar">
					<div className="rr-co-seg" role="group" aria-label="Billing period">
						{period('month', 'Monthly')}
						{period('year', 'Yearly')}
					</div>
					{months !== null && <span className="rr-co-note">Yearly: 12 months for the price of {months}</span>}
				</div>
			)}
			<fieldset className="rr-co-rows-list" aria-label="Plan" disabled={busy}>
				{visiblePlans.map((plan) => {
					const on = plan.stripePriceId === selectedPlan?.stripePriceId;
					const yearly = plan.interval === 'year';
					// The held plan is marked at the other period too, with the period it is billed at
					let mark = '';
					if (current && current.nickname === plan.nickname) mark = current.interval === plan.interval ? 'Current plan' : `Current, billed ${current.interval === 'year' ? 'yearly' : 'monthly'}`;
					return (
						// Keyed by tier, so a row and its focus stay across the period switch
						<label key={plan.nickname} className={on ? 'rr-co-row is-on' : 'rr-co-row'}>
							<input type="radio" name={group} value={plan.stripePriceId} checked={on} onChange={() => onSelectPlan(plan)} />
							<span className="rr-co-row-who">
								<span className="rr-co-row-name">{plan.nickname}</span>
								{mark && <span className="rr-co-row-mark">{mark}</span>}
							</span>
							<span className="rr-co-row-tokens">{formatCount(planTokens(plan) ?? 0)} tokens a month</span>
							<span className="rr-co-row-price">
								{/* A year is shown by the month, rounded up to a whole dollar, over what is charged */}
								<b>{yearly ? formatPrice(Math.ceil(plan.amountCents / 1200) * 100, plan.currency) : planAmount(plan)} / month</b>
								<small>{yearly ? `${planAmount(plan)} billed yearly` : 'Billed monthly'}</small>
							</span>
						</label>
					);
				})}
			</fieldset>
			<p className="rr-co-note is-line" aria-live="polite">{consequence}</p>
			{footer}
		</div>
	);
};
