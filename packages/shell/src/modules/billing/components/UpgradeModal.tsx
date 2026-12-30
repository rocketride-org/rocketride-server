// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * UpgradeModal -- modal dialog for changing a subscription plan.
 *
 * Rendered through the stock {@link Modal} (one
 * stock Modal for every dialog). The Modal owns the backdrop, box, header,
 * and footer chrome -- including the zIndex 2000 overlay layer that stacks
 * above record panels (DetailPanel, zIndex 1500) and the shared
 * Escape-closes-topmost-layer behavior. This file supplies only the body
 * content and the footer actions.
 *
 * RocketRide's own plans show as rows (PlanRows), with one line that says
 * what the chosen one does (planChange.ts). A store app's plans show in the
 * PlanPicker card grid, the user's current plan highlighted and disabled.
 * On confirmation, calls the host's upgrade callback which swaps the
 * Stripe subscription item server-side with proration.
 */

import React, { useState, useMemo, type CSSProperties } from 'react';
import { Modal } from '../../../components/modal/Modal';
import { PlanPicker, PlanRows, planAmount, plansFitRows } from '../../checkout/PlanPicker';
import type { CheckoutPlan } from '../../checkout/types';
import { useShellLook } from '../../../components/workspace/WorkspaceContext';
import { injectCheckoutStyles, lookClass } from '../../checkout/checkoutStyles';
import { parseWireDate } from '../../account/components/shared';
import { PLATFORM_APP_ID } from '../platform';
import { changeBlocked, changeLabel, changeLine, changeReceipt } from '../planChange';
import type { PlanChangeResult } from '../planChange';

// =============================================================================
// STYLES
// =============================================================================

const S = {
	/**
	 * Scrollable body region. The hand-rolled dialog capped the whole box at
	 * 80vh and scrolled it; the stock Modal owns the box chrome, so the cap
	 * moves onto the body content instead (header and footer stay in view).
	 */
	body: {
		maxHeight: '60vh',
		overflowY: 'auto' as const,
		// A scrolling box clips at its padding edge, and a plan card draws its outline outside its own box (up to
		// 2px when selected: checkoutStyles `.rr-co-card.is-on`). The padding gives the outline room; the margin
		// takes it back, so the cards still line up with the rows above and below.
		padding: 2,
		margin: -2,
		scrollbarWidth: 'thin' as const,
		// The REAL token is --rr-bg-scrollbar-thumb (the old --rr-scrollbar-thumb
		// name never existed, so this always fell back to the hardcoded grey).
		scrollbarColor: 'var(--rr-bg-scrollbar-thumb, rgba(121, 121, 121, 0.4)) transparent',
	} as CSSProperties,

	/** Current plan info banner. */
	currentPlan: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		padding: '10px 14px',
		marginBottom: 16,
		background: 'var(--rr-bg-surface-alt)',
		border: '1px solid var(--rr-border)',
		borderRadius: 8,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.5,
	} as CSSProperties,

	/** Label for the current plan info. */
	currentLabel: {
		fontSize: 10,
		fontWeight: 700,
		letterSpacing: 1,
		textTransform: 'uppercase' as const,
		color: 'var(--rr-text-disabled)',
		flexShrink: 0,
	} as CSSProperties,

	/** Emphasised plan name inside the info banner. */
	planName: {
		color: 'var(--rr-text-primary)',
		fontWeight: 600,
	} as CSSProperties,

	/** Proration explanation note shown under the picker for a valid selection. */
	prorationNote: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.5,
		marginTop: 8,
	} as CSSProperties,

	/** Success message. */
	success: {
		padding: 16,
		textAlign: 'center' as const,
		color: 'var(--rr-color-success)',
		fontSize: 14,
		fontWeight: 600,
	} as CSSProperties,

	/** Error message. */
	error: {
		marginTop: 8,
		padding: 10,
		background: 'var(--rr-bg-surface-alt)',
		color: 'var(--rr-color-error)',
		borderRadius: 8,
		fontSize: 13,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for the UpgradeModal component. */
export interface UpgradeModalProps {
	/** All plans from app_prices for the subscribed app. */
	plans: CheckoutPlan[];
	/** Stripe price_* ID of the user's current subscription plan. */
	currentPriceId: string;
	/** Human-readable name of the current plan (e.g. "Pro Monthly"). */
	currentPlanName: string | null;
	/**
	 * Optional Stripe price_* to preselect on open (e.g. the plan a user clicked
	 * on the pricing page), so they land on the proration summary ready to
	 * confirm. Ignored if it equals the current plan. Defaults to no selection.
	 */
	preselectedPriceId?: string;
	/** Called when the user confirms the plan change. Returns the server's result where the host has it. */
	onUpgrade: (newPriceId: string) => Promise<PlanChangeResult | void>;
	/** Called when the modal is dismissed. */
	onClose: () => void;
	/** The app whose plan changes; needed only when its plans may have failed to load. */
	appId?: string;
	/** When the current period ends (ISO); without it the dialog names no date. */
	renewsAt?: string | null;
	/** The current plan's period, to open on when that plan is no longer sold. */
	currentInterval?: string | null;
	/** The subscription's status; a past-due or trialing plan cannot be changed. */
	status?: string;
	/** True when the plan is set to end at the period's end; it cannot be changed then. */
	cancelAtPeriodEnd?: boolean;
	/** Why the plans could not be read, or null. */
	plansError?: string | null;
	/** Reads the plans again. */
	onRetryPlans?: () => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Whether a plan may appear in the upgrade picker: not a top-up pack, not a
 * hidden promo-base plan, not action-only, and not deactivated. Applied to
 * both the picker grid and preselected plans so a hidden plan can never be
 * reached via `preselectedPriceId`.
 */
const isVisibleSubscriptionPlan = (p: CheckoutPlan): boolean =>
	p.metadata?.kind !== 'topup' &&
	p.metadata?.kind !== 'promo_base' &&
	!p.metadata?.action &&
	p.isActive !== false;

/**
 * A renewal date as the dialog says it ("Jan 19").
 *
 * @param iso - The wire date, or nothing.
 * @returns The day, or null when there is none to read.
 */
function dayOf(iso: string | null | undefined): string | null {
	const date = iso ? parseWireDate(iso) : null;
	return date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) : null;
}

/**
 * Modal dialog for changing a subscription plan: rows for RocketRide's own
 * plans, cards for a store app's.
 */
export const UpgradeModal: React.FC<UpgradeModalProps> = (props) => {
	const visible = props.plans.filter(isVisibleSubscriptionPlan);
	const rows = visible.length > 0 ? plansFitRows(visible.find((p) => p.appId !== PLATFORM_APP_ID)?.appId ?? PLATFORM_APP_ID, visible) : props.appId === PLATFORM_APP_ID;
	return rows ? <RowsUpgradeModal {...props} /> : <CardsUpgradeModal {...props} />;
};

/**
 * Change plan for RocketRide's own plans. The rows open on the current plan;
 * the line under them, the button and the receipt say what the server does.
 */
const RowsUpgradeModal: React.FC<UpgradeModalProps> = ({ plans, currentPriceId, currentPlanName, preselectedPriceId, onUpgrade, onClose, renewsAt, currentInterval, status, cancelAtPeriodEnd = false, plansError, onRetryPlans }) => {
	const [selectedId, setSelectedId] = useState(preselectedPriceId || currentPriceId);
	const [changing, setChanging] = useState(false);
	// Worked out once, when the server answers: the host's refresh then moves the current plan
	const [receipt, setReceipt] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);

	const visible = useMemo(() => plans.filter(isVisibleSubscriptionPlan), [plans]);
	// Among all the plans: the current one may be a plan that is no longer offered
	const current = plans.find((p) => p.stripePriceId === currentPriceId) ?? null;
	const selected = visible.find((p) => p.stripePriceId === selectedId) ?? null;
	const day = dayOf(renewsAt);
	const blocked = changeBlocked(status, cancelAtPeriodEnd, day);
	const canConfirm = !!selected && selected.stripePriceId !== currentPriceId && !blocked && !changing;
	// Opened for one plan (the pricing page): that plan alone, without the rows
	const compact = !!preselectedPriceId && preselectedPriceId !== currentPriceId && !!selected;
	const line = blocked ?? (selected ? changeLine(current, selected, day) : null);

	/** Changes the plan, then keeps what was done on screen until it is dismissed. */
	const handleConfirm = async () => {
		if (!selected || !canConfirm) return;
		setChanging(true);
		setError(null);
		try {
			const result = await onUpgrade(selected.stripePriceId);
			setReceipt(changeReceipt(current, selected, dayOf(result?.effectiveDate) ?? day, result?.direction));
		} catch (e: any) {
			setError(e?.message ?? 'Plan change failed. Please try again.');
		} finally {
			setChanging(false);
		}
	};

	const desk = useShellLook() === 'desktop';
	injectCheckoutStyles();

	let body: React.ReactElement;
	if (receipt) {
		body = <div className="rr-co-tu-ok" role="status">{receipt}</div>;
	} else if (visible.length === 0 && plansError) {
		body = (
			<>
				<div className="rr-co-tu-error" role="alert">{plansError}</div>
				{onRetryPlans && <button type="button" className="rr-co-btn is-retry" onClick={onRetryPlans}>Try again</button>}
			</>
		);
	} else {
		body = (
			<div className="rr-co-tu-body">
				{compact && selected ? (
					<>
						<div style={S.currentPlan}>
							<span style={S.currentLabel}>Switch to</span>
							<span style={S.planName}>{selected.nickname} &middot; {planAmount(selected)}</span>
						</div>
						<p className="rr-co-note is-line">{line}</p>
					</>
				) : (
					<PlanRows
						plans={visible}
						selectedPlan={selected}
						onSelectPlan={(plan) => {
							setSelectedId(plan.stripePriceId);
							setError(null);
						}}
						currentPriceId={currentPriceId}
						defaultInterval={(current?.interval || currentInterval) === 'year' ? 'year' : 'month'}
						busy={changing}
						intro={current ? null : currentPlanName && `You are on ${currentPlanName}.`}
						consequence={line}
					/>
				)}
				{error && <div className="rr-co-tu-error" role="alert">{error}</div>}
			</div>
		);
	}

	return (
		/* As the token purchase: no corner ✕, and nothing dismisses the dialog while the change is in flight. */
		<Modal
			title="Change plan"
			onClose={onClose}
			width={600}
			showClose={false}
			className={lookClass(desk, 'rr-co-dlg is-rows')}
			closeOnEscape={!changing}
			footer={receipt ? (
				<button type="button" className="rr-co-btn is-primary" onClick={onClose} autoFocus>Done</button>
			) : (
				<>
					<button type="button" className="rr-co-btn" onClick={onClose} disabled={changing}>Cancel</button>
					<button type="button" className={canConfirm ? 'rr-co-btn is-primary' : 'rr-co-btn is-primary is-wait'} onClick={handleConfirm} disabled={!canConfirm}>
						{changing ? 'Changing plan…' : selected ? changeLabel(current, selected) : 'Select a plan'}
					</button>
				</>
			)}
		>
			{body}
		</Modal>
	);
};

/**
 * Change plan for a store app's plans.
 *
 * Displays the PlanPicker grid with the current plan disabled. The user
 * selects a new plan and clicks Confirm to trigger the server-side
 * Stripe subscription modification with proration.
 */
const CardsUpgradeModal: React.FC<UpgradeModalProps> = ({
	plans,
	currentPriceId,
	currentPlanName,
	preselectedPriceId,
	onUpgrade,
	onClose,
}) => {
	const [selectedPlan, setSelectedPlan] = useState<CheckoutPlan | null>(
		() => (preselectedPriceId && preselectedPriceId !== currentPriceId
			? plans.find((p) => p.stripePriceId === preselectedPriceId && isVisibleSubscriptionPlan(p)) ?? null
			: null),
	);
	const [upgrading, setUpgrading] = useState(false);
	const [success, setSuccess] = useState(false);
	const [error, setError] = useState<string | null>(null);

	// Filter out top-up packs, hidden promo-base plans, and action-only plans
	const subscriptionPlans = useMemo(
		() => plans.filter(isVisibleSubscriptionPlan),
		[plans],
	);

	/** Whether the selected plan differs from the current plan. */
	const isValidSelection = selectedPlan && selectedPlan.stripePriceId !== currentPriceId;

	/**
	 * When opened with a preselected plan (e.g. from the pricing page), show a
	 * focused confirmation of that plan instead of the full plan picker.
	 */
	const compact = !!preselectedPriceId && isValidSelection;

	/**
	 * Determine if the selected plan is an upgrade or downgrade. Matches the
	 * server (change_subscription_plan), which compares RAW price amounts: a
	 * higher amount is an immediate prorated upgrade, a lower one is scheduled
	 * for the next renewal. (Comparing normalized monthly cost mislabels
	 * cross-interval switches, e.g. monthly→annual.)
	 */
	const changeDirection = useMemo(() => {
		if (!selectedPlan) return null;
		const currentPlan = subscriptionPlans.find((p) => p.stripePriceId === currentPriceId);
		if (!currentPlan) return 'change';
		if (selectedPlan.amountCents > currentPlan.amountCents) return 'upgrade';
		if (selectedPlan.amountCents < currentPlan.amountCents) return 'downgrade';
		return 'change';
	}, [selectedPlan, currentPriceId, subscriptionPlans]);

	/** Handle plan selection -- skip if it's the current plan. */
	const handleSelect = (plan: CheckoutPlan) => {
		if (plan.stripePriceId === currentPriceId) return;
		setSelectedPlan(plan);
		setError(null);
	};

	/** Handle upgrade confirmation. */
	const handleConfirm = async () => {
		if (!selectedPlan || upgrading || !isValidSelection) return;
		setUpgrading(true);
		setError(null);
		try {
			await onUpgrade(selectedPlan.stripePriceId);
			setSuccess(true);
			// Auto-close after a brief success display
			setTimeout(() => onClose(), 1500);
		} catch (e: any) {
			setError(e?.message ?? 'Plan change failed. Please try again.');
		} finally {
			setUpgrading(false);
		}
	};

	/** Build the confirm button label based on selection state. */
	const buttonLabel = () => {
		if (upgrading) return 'Processing...';
		if (!selectedPlan) return 'Select a plan';
		if (!isValidSelection) return 'Current plan';
		const verb = changeDirection === 'downgrade' ? 'Downgrade' : 'Upgrade';
		return `${verb} to ${selectedPlan.nickname} (${planAmount(selectedPlan)})`;
	};

	// The active app picks the look, as it does for Settings (checkoutStyles)
	const desk = useShellLook() === 'desktop';
	injectCheckoutStyles();


	return (
		/* Stock Modal: inert backdrop (clicking outside never closes), Escape
		   closes only the topmost overlay layer. No corner ✕ (showClose false):
		   dismissal is the footer Cancel, Escape, or the success auto-close timer
		   (refined popup policy 2026-07-08 — no redundant ✕ when an explicit
		   close or auto-dismiss exists). Escape is suppressed while the plan
		   change is in flight, mirroring the disabled Cancel button. */
		<Modal
			title="Change Plan"
			onClose={onClose}
			width={600}
			showClose={false}
			className={lookClass(desk, 'rr-co-dlg')}
			closeOnEscape={!upgrading}
			footer={success ? undefined : (
				<>
					{/* Cancel — the dialog's explicit dismiss control. */}
					<button
						type="button"
						className="rr-co-btn"
						onClick={onClose}
						disabled={upgrading}
					>
						Cancel
					</button>
					{/* Confirm — label reflects selection and in-flight state. */}
					<button
						type="button"
						className={isValidSelection && !upgrading ? 'rr-co-btn is-primary' : 'rr-co-btn is-primary is-wait'}
						onClick={handleConfirm}
						disabled={!isValidSelection || upgrading}
					>
						{buttonLabel()}
					</button>
				</>
			)}
		>
			{success ? (
				/* Success confirmation — shown briefly until the auto-close timer
				   dismisses the dialog (the footer is dropped in this state). */
				<div style={S.success}>
					{changeDirection === 'downgrade'
						? 'Downgrade scheduled! Your current plan stays active until the end of this billing period.'
						: 'Plan upgraded! Your new features and prorated token credits are available now.'}
				</div>
			) : (
				<div style={S.body}>
					{compact && selectedPlan ? (
						/* Focused confirmation: caller preselected the plan, so summarise
						   it instead of re-showing the picker. */
						<div style={S.currentPlan}>
							<span style={S.currentLabel}>Switch to</span>
							<span style={S.planName}>
								{selectedPlan.nickname} &middot; {planAmount(selectedPlan)}
							</span>
						</div>
					) : (
						<>
							{/* Current plan info */}
							<div style={S.currentPlan}>
								<span style={S.currentLabel}>Current</span>
								<span style={S.planName}>
									{currentPlanName ?? 'Unknown plan'}
								</span>
							</div>

							{/* Plan picker -- reuses the same card grid */}
							<PlanPicker
								plans={subscriptionPlans}
								selectedPlan={selectedPlan}
								onSelectPlan={handleSelect}
								currentPriceId={currentPriceId}
							/>
						</>
					)}

					{/* Proration info -- explains what happens on upgrade vs downgrade */}
					{isValidSelection && changeDirection === 'upgrade' && (
						<div style={S.prorationNote}>
							You will be charged the prorated difference for the remainder of your current billing period. Token credits will be adjusted accordingly.
						</div>
					)}
					{isValidSelection && changeDirection === 'downgrade' && (
						<div style={S.prorationNote}>
							Your current plan will remain active until the end of your billing period. The new plan takes effect at your next renewal.
						</div>
					)}

					{/* Error banner */}
					{error && <div style={S.error}>{error}</div>}
				</div>
			)}
		</Modal>
	);
};
