// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TopUpModal -- modal dialog for purchasing token top-up packs.
 *
 * Rendered through the stock {@link Modal} (one
 * stock Modal for every dialog). The Modal owns the backdrop, box, header,
 * and footer chrome -- including the zIndex 2000 overlay layer that stacks
 * above record panels (DetailPanel, zIndex 1500) and the shared
 * Escape-closes-topmost-layer behavior. This file supplies only the body
 * content and the footer actions.
 *
 * Reuses the PlanPicker card grid to display top-up plans (filtered by
 * metadata.kind === 'topup'). On selection and confirmation, calls the
 * host's purchase callback which charges the customer's card on file
 * via a server-side PaymentIntent.
 *
 * No Stripe Elements or payment form -- the customer's existing payment
 * method is charged directly. If 3D Secure is required (rare), the host
 * handles the confirmation separately.
 */

import React, { useState, useMemo } from 'react';
import { Modal } from '../../../components/modal/Modal';
import { Banner } from '../../../components/banner/Banner';
import { PlanPicker, planAmount } from '../../checkout/PlanPicker';
import type { CheckoutPlan } from '../../checkout/types';
import { formatCount, owedNotice } from '../../account/components/billingReads';
import { useShellLook } from '../../../components/workspace/WorkspaceContext';
import { injectCheckoutStyles, lookClass } from '../../checkout/checkoutStyles';

// =============================================================================
// PROPS
// =============================================================================

/**
 * The purchase status of a pack paid on Stripe's Checkout page instead of with
 * a card on file: the page has been opened, and the tokens arrive when Stripe
 * confirms the payment.
 */
export const TOPUP_OPENED_CHECKOUT = 'opened_checkout';

/**
 * How the server's refusal of a card-on-file purchase begins when the org has
 * no card on file (the SaaS extension's own sentence). The purchase then goes
 * to Stripe's Checkout page.
 */
export const NO_CARD_ON_FILE = 'No payment method on file';

/** Props for the TopUpModal component. */
export interface TopUpModalProps {
	/** All plans from app_prices -- the modal filters to kind='topup'. */
	plans: CheckoutPlan[];
	/** Called when the user confirms a purchase. Returns status from the server. */
	onPurchase: (plan: CheckoutPlan) => Promise<{ status: string; clientSecret?: string }>;
	/** Called when the modal is dismissed. */
	onClose: () => void;
	/** Tokens already used past the balance; the purchase pays for them first. Absent or 0 = none. */
	owedTokens?: number;
	/**
	 * Given by a host that shows the new balance itself (the plan box): the dialog
	 * then closes as soon as the charge succeeds and hands it the tokens bought
	 * (null when the pack does not say). Without it the dialog shows a receipt.
	 */
	onPurchased?: (tokens: number | null) => void;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The tokens a top-up pack grants, read from its plan metadata
 * (`credits.initial.tokens`), or null when the pack does not say.
 *
 * @param plan - The selected pack.
 * @returns The token count, or null.
 */
function packTokens(plan: CheckoutPlan | null): number | null {
	const credits = (plan?.metadata as { credits?: { initial?: Record<string, unknown> } } | null | undefined)?.credits;
	const tokens = credits?.initial?.tokens;
	return typeof tokens === 'number' ? tokens : null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Modal dialog for purchasing token top-up packs. */
export const TopUpModal: React.FC<TopUpModalProps> = ({ plans, onPurchase, onClose, owedTokens = 0, onPurchased }) => {
	const [selectedPlan, setSelectedPlan] = useState<CheckoutPlan | null>(null);
	const [purchasing, setPurchasing] = useState(false);
	const [success, setSuccess] = useState(false);
	const [error, setError] = useState<string | null>(null);

	// Filter to top-up plans only
	const topupPlans = useMemo(
		() => plans.filter((p) => p.metadata?.kind === 'topup' && p.isActive !== false),
		[plans],
	);

	// Tokens the selected pack grants (null when it does not say).
	const granted = packTokens(selectedPlan);

	/** Handle purchase confirmation. */
	const handleConfirm = async () => {
		if (!selectedPlan || purchasing) return;
		setPurchasing(true);
		setError(null);
		try {
			const result = await onPurchase(selectedPlan);
			if (result.status === 'succeeded') {
				// The plan box shows the result; elsewhere the dialog keeps a receipt until it is dismissed
				if (onPurchased) {
					onPurchased(granted);
					onClose();
				} else setSuccess(true);
			} else if (result.status === TOPUP_OPENED_CHECKOUT) {
				// Paid on Stripe's page: nothing more to do here.
				onClose();
			} else if (result.status === 'requires_action') {
				// 3DS required -- for now show a message; full inline handling is future work
				setError('Your card requires additional verification. Please try using the Stripe billing portal.');
			}
		} catch (e: any) {
			setError(e?.message ?? 'Purchase failed. Please try again.');
		} finally {
			setPurchasing(false);
		}
	};

	// The active app picks the look, as it does for Settings (checkoutStyles)
	const desk = useShellLook() === 'desktop';
	injectCheckoutStyles();

	return (
		/* Stock Modal: inert backdrop (clicking outside never closes), Escape
		   closes only the topmost overlay layer. No corner ✕ (showClose false):
		   dismissal is the footer Cancel or Done, or Escape (refined popup policy
		   2026-07-08 — no redundant ✕ when an explicit close exists). Escape is
		   suppressed while the purchase is in flight, mirroring the disabled Cancel
		   button. */
		<Modal
			title="Add More Capacity"
			onClose={onClose}
			width={600}
			showClose={false}
			className={lookClass(desk, 'rr-co-dlg')}
			closeOnEscape={!purchasing}
			footer={success ? (
				<button type="button" className="rr-co-btn is-primary" onClick={onClose}>
					Done
				</button>
			) : (
				<>
					{/* Cancel — the dialog's explicit dismiss control. */}
					<button
						type="button"
						className="rr-co-btn"
						onClick={onClose}
						disabled={purchasing}
					>
						Cancel
					</button>
					{/* Confirm — label reflects selection and in-flight state. */}
					<button
						type="button"
						className={selectedPlan && !purchasing ? 'rr-co-btn is-primary' : 'rr-co-btn is-primary is-wait'}
						onClick={handleConfirm}
						disabled={!selectedPlan || purchasing}
					>
						{purchasing ? 'Purchasing…' : selectedPlan ? `Purchase ${planAmount(selectedPlan)}` : 'Select a pack'}
					</button>
				</>
			)}
		>
			{success ? (
				/* The receipt, where no plan box is on screen to show the new balance (Settings, VS Code). */
				<div className="rr-co-tu-ok" role="status">
					{granted != null ? `${formatCount(granted)} tokens added.` : 'Tokens added.'}
				</div>
			) : (
				<div className={purchasing ? 'rr-co-tu-body is-buying' : 'rr-co-tu-body'} aria-busy={purchasing}>
					{/* Plan picker -- reuses the same card grid */}
					<PlanPicker
						plans={topupPlans}
						selectedPlan={selectedPlan}
						// The receipt reads the selection: it stays the pack being bought (the keyboard can still reach the cards)
						onSelectPlan={(plan) => { if (!purchasing) setSelectedPlan(plan); }}
					/>

					{/* Tokens already used past the balance come off this purchase first. */}
					{owedTokens > 0 && (
						<div className="rr-co-tu-owed">
							<Banner variant="info">{owedNotice(owedTokens, granted)}</Banner>
						</div>
					)}

					{/* Error banner */}
					{error && <div className="rr-co-tu-error">{error}</div>}
				</div>
			)}
		</Modal>
	);
};
