// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The offer a Play makes in an organization with no developer id: what is
 * missing, and the registration itself, in one dialog.
 *
 * The words come from `developerOffer` (`../developerRequired`). An org
 * admin (or a viewer the host cannot place) types the id and registers it
 * here; the dialog stays open while the server answers, shows a refusal in
 * place (the id is taken, the viewer is not an admin), and closes when the
 * id is theirs. A member sees who to ask and one button.
 *
 * While the server is claiming the id, Cancel and Escape do nothing: the
 * id is permanent once claimed, and a dialog gone mid-claim would leave the
 * user not knowing whether it was. Enter in the field registers.
 *
 * Shell controls only: ConfirmDialog, InputField.
 */

import React, { useCallback, useState } from 'react';
import type { CSSProperties } from 'react';
import { ConfirmDialog, InputField } from 'shell';

import type { IDeveloperOffer } from '../developerRequired';

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	field: {
		marginTop: 12,
	},
	error: {
		marginTop: 6,
		color: 'var(--rr-color-error)',
		fontSize: 12,
	},
};

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link DeveloperRequiredDialog}. */
export interface IDeveloperRequiredDialogProps {
	/** The offer to show (developerOffer). */
	offer: IDeveloperOffer;
	/** Claims the id for the organization; resolves to the id as registered. Absent: this host cannot register, and the offer only explains. */
	onRegister?: (developerId: string) => Promise<string>;
	/** Called when the dialog is done: with the id once it is registered, with nothing when it was dismissed. */
	onClose: (registered?: string) => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the offer, with the registration when the viewer may register.
 *
 * @param props - See {@link IDeveloperRequiredDialogProps}.
 * @returns The dialog.
 */
export const DeveloperRequiredDialog: React.FC<IDeveloperRequiredDialogProps> = ({ offer, onRegister, onClose }) => {
	const [slug, setSlug] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const registers = offer.canRegister !== false && !!onRegister;

	const confirm = useCallback((): void => {
		// A member, or a host that cannot register: the one button acknowledges
		if (!registers || !onRegister) {
			onClose();
			return;
		}
		const id = slug.trim();
		if (!id || busy) return;
		setBusy(true);
		setError('');
		onRegister(id).then(
			(registered) => onClose(registered),
			(err: unknown) => {
				// The server's own words: the id is taken, or the viewer is no admin
				setError(err instanceof Error ? err.message : String(err));
				setBusy(false);
			}
		);
	}, [registers, onRegister, onClose, slug, busy]);

	return (
		<ConfirmDialog
			title={offer.title}
			message={
				<>
					{offer.message}
					{registers && (
						<div style={styles.field}>
							<InputField
								placeholder="developer id (e.g. acme_labs)"
								value={slug}
								onChange={(e) => setSlug(e.target.value)}
								onKeyDown={(e) => {
									if (e.key !== 'Enter') return;
									e.preventDefault();
									confirm();
								}}
								disabled={busy}
								autoFocus
							/>
							{error ? <div style={styles.error}>{error}</div> : null}
						</div>
					)}
				</>
			}
			confirmLabel={registers ? (busy ? 'Registering…' : offer.confirmLabel) : 'OK'}
			cancelLabel={offer.cancelLabel}
			confirmDisabled={registers && (busy || !slug.trim())}
			onConfirm={confirm}
			onCancel={() => {
				// Not while the claim is in flight (see above)
				if (!busy) onClose();
			}}
		/>
	);
};

export default DeveloperRequiredDialog;
