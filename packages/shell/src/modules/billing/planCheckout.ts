// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A first plan bought from the Desktop's plan box. The box notes its balance
 * and asks for the checkout; the checkout then closes without a receipt, and
 * the box shows the tokens when they arrive. Held here, not in the box: the
 * Desktop draws the box anew when it moves.
 */

import { useSyncExternalStore } from 'react';
import { ConnectionManager } from '../../connection/connection';

/** The purchase under way. */
export interface PlanCheckout {
	/** The org buying the plan. */
	orgId: string;
	/** Its token balance before. */
	tokens: number;
	/** True once the payment was submitted: the checkout is closed and the tokens are on their way. */
	paid: boolean;
}

let current: PlanCheckout | null = null;
const listeners = new Set<() => void>();
/** Stops listening for the checkout being dismissed. */
let offDismissed: (() => void) | null = null;

function set(next: PlanCheckout | null): void {
	current = next;
	listeners.forEach((listener) => listener());
}

/**
 * Notes that the plan box asks for the checkout. Dismissing it forgets this.
 *
 * @param orgId - The org.
 * @param tokens - Its token balance now.
 */
export function beginPlanCheckout(orgId: string, tokens: number): void {
	offDismissed ??= ConnectionManager.getInstance().on('shell:checkoutDismissed', endPlanCheckout);
	set({ orgId, tokens, paid: false });
}

/** Whether the checkout now opening was asked for by the plan box. */
export function isPlanBoxCheckout(): boolean {
	return !!current && !current.paid;
}

/**
 * Notes that the plan box's checkout was paid and has closed. A checkout
 * dismissed after this is another purchase's, and no longer forgets this one.
 *
 * @param orgId - The org that paid.
 * @returns False when the box asked for another org (the workspace changed while the checkout was open): the box shows nothing, so the checkout says the result itself.
 */
export function planCheckoutPaid(orgId: string): boolean {
	if (current?.orgId !== orgId) {
		endPlanCheckout();
		return false;
	}
	offDismissed?.();
	offDismissed = null;
	set({ ...current, paid: true });
	return true;
}

/** Forgets the purchase: dismissed, or its tokens are shown. */
export function endPlanCheckout(): void {
	offDismissed?.();
	offDismissed = null;
	set(null);
}

/** The plan box's purchase under way, or null. */
export function usePlanCheckout(): PlanCheckout | null {
	const read = (): PlanCheckout | null => current;
	return useSyncExternalStore((listener) => {
		listeners.add(listener);
		return () => listeners.delete(listener);
	}, read, read);
}
