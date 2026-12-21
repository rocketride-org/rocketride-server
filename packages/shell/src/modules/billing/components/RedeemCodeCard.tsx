// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// REDEEM CODE CARD: a code that adds tokens to the workspace, in Billing
// =============================================================================
//
// Anyone who can see Billing can redeem; the workspace is credited. A code
// is checked first: one that is a discount is never redeemed here (it
// belongs to checkout, where a plan is chosen), so the card says where to
// use it. After a redeem the server pushes the account update, which
// reloads the balance and the token lots.
// =============================================================================

import React, { useState } from 'react';
import { ConnectionManager } from '../../../connection/connection';
import { injectSettingsStyles } from '../../../components/settings/settingsStyles';
import type { PromoRedemption, PromoValidation } from '../../checkout/types';

/** The two billing calls the card makes. */
export interface IRedeemBilling {
	/** Checks a code. */
	validatePromoCode(orgId: string, code: string): Promise<PromoValidation>;
	/** Redeems a credit code for the workspace. */
	redeemPromoCode(orgId: string, code: string): Promise<PromoRedemption>;
}

/** What a try at a code ended with. */
export type RedeemResult = { kind: 'error'; text: string } | { kind: 'hint'; text: string } | { kind: 'done'; text: string };

/** The words for a discount code. */
export const DISCOUNT_HINT = 'This code is a discount. Use it when you subscribe.';

/**
 * Checks a code and, when it is a credit code, redeems it.
 *
 * @param billing - The billing calls.
 * @param orgId - The workspace to credit.
 * @param code - The code as typed.
 * @returns What to show.
 */
export async function redeemCode(billing: IRedeemBilling, orgId: string, code: string): Promise<RedeemResult> {
	try {
		// Step 1: check it; a code that is not valid stops here
		const validation = await billing.validatePromoCode(orgId, code);
		if (!validation.valid) return { kind: 'error', text: validation.reason ?? 'This code is not valid or has expired.' };

		// Step 2: a code for no app is a checkout discount: never redeemed here
		if (!validation.appId) return { kind: 'hint', text: DISCOUNT_HINT };

		// Step 3: redeem, and say what it added
		const redemption = await billing.redeemPromoCode(orgId, code);
		const tokens = redemption.credits?.tokens;
		return { kind: 'done', text: typeof tokens === 'number' ? `Added ${tokens.toLocaleString('en-US')} tokens.` : 'Code redeemed.' };
	} catch (err) {
		return { kind: 'error', text: err instanceof Error && err.message ? err.message : 'Could not redeem this code. Try again.' };
	}
}

/**
 * The "Redeem a code" card.
 *
 * @returns The card.
 */
export const RedeemCodeCard: React.FC = () => {
	injectSettingsStyles();
	const [code, setCode] = useState('');
	const [busy, setBusy] = useState(false);
	const [result, setResult] = useState<RedeemResult | null>(null);

	/** Checks and redeems the typed code. */
	const handleSubmit = async (e: React.FormEvent): Promise<void> => {
		e.preventDefault();
		const trimmed = code.trim();
		if (!trimmed || busy) return;

		// The workspace comes from the signed-in account
		const client = ConnectionManager.getInstance().getClient();
		const info = ConnectionManager.getInstance().getAccountInfo();
		const orgId = info?.userId ? info.organization?.id : undefined;
		if (!client || !orgId) {
			setResult({ kind: 'error', text: 'Still connecting. Try again in a moment.' });
			return;
		}

		setBusy(true);
		setResult(null);
		const next = await redeemCode(client.billing, orgId, trimmed);
		setBusy(false);
		setResult(next);
		if (next.kind === 'done') setCode('');
	};

	const isError = result?.kind === 'error';
	return (
		<div className="rr-set-card">
			<p style={{ margin: '14px 0 0', fontSize: 13, fontWeight: 600 }}>Redeem a code</p>
			<form onSubmit={handleSubmit} noValidate style={{ padding: '10px 0 14px' }}>
				<div style={{ display: 'flex', alignItems: 'center' }}>
					<input
						className={`rr-set-input${isError ? ' is-error' : ''}`}
						style={{ flex: 1, minWidth: 0, maxWidth: 320 }}
						value={code}
						onChange={(e) => {
							setCode(e.target.value);
							if (isError) setResult(null);
						}}
						placeholder="Code"
						aria-label="Code"
						aria-invalid={isError}
						aria-describedby={result ? 'rr-redeem-msg' : undefined}
						autoComplete="off"
						spellCheck={false}
					/>
					<button type="submit" className="rr-set-btn" style={{ marginLeft: 8 }} disabled={busy || !code.trim()} aria-busy={busy}>
						{busy ? 'Redeeming' : 'Redeem'}
					</button>
				</div>
				{result && (
					<p id="rr-redeem-msg" role={isError ? 'alert' : 'status'} className={isError ? 'rr-set-error' : 'rr-set-note'} style={{ margin: '6px 0 0' }}>
						{result.text}
					</p>
				)}
			</form>
		</div>
	);
};
