// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's model menu, once the first turn's model can answer: the model chip (ConnectChip, plain)
 * opens a short list, the model a first turn asks and the default of each provider that can answer now, with
 * "More models and providers" opening the tray in the prompt box (ConnectTray: every provider's models, and the
 * media models). While the tray is open a press on the chip closes it.
 */

import { forwardRef, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Check } from 'lucide-react';
import { AnchoredPopup, commonStyles, PopupRow } from 'shell';
import type { AgentStartModel } from 'shared/modules/agent/host';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { fadeIn } from '../mode/stageMotion';
import { ConnectChip } from './ConnectModelCard';
import type { ModelAllowed } from './readiness';
import { shortModels } from './shortModels';
import { FOLD_MS } from './startMotion';

const styles: Record<string, CSSProperties> = {
	slot: { position: 'relative', display: 'inline-flex', flexShrink: 0, minWidth: 0, maxWidth: '100%' },
	popup: { ...commonStyles.popupMenu, width: 280, boxSizing: 'border-box' },
	// the tray opens as the menu goes: it fades where it is, gone by half the tray's way so the two are not read together, and takes no more presses
	leaving: { opacity: 0, pointerEvents: 'none', transition: `opacity ${FOLD_MS / 2}ms ease-out` },
	check: { display: 'flex', flexShrink: 0, width: 14 },
	title: { ...commonStyles.textEllipsis, flex: 1, minWidth: 0 },
	provider: { flexShrink: 0, fontSize: 12, color: 'var(--rr-text-secondary)' },
	more: { marginTop: 4, paddingTop: 4, borderTop: '1px solid var(--rr-border)' },
};

/** The menu's last row: the tray, with every provider's models and the media models. */
const MORE_MODELS = 'More models and providers';

/** Fades the menu in as it is drawn, from the part of it this is the ref of; one function, so a redraw does not fade it again. */
const fadeMenu = (part: HTMLElement | null): void => fadeIn(part?.parentElement);

export interface StartModelMenuProps {
	setup: ModelSetup;
	model: AgentStartModel;
	/** The chip's text: the title of the model the first turn asks (chipText). */
	text: string;
	/** The tray is open, and its id: a press on the chip then closes it (`onToggleTray`). */
	trayOpen: boolean;
	trayId: string;
	/** A key is being saved: a press on the chip does nothing. */
	busy: boolean;
	disabled: boolean;
	/** Whether a provider's connection allows a model; the menu leaves out those it does not. */
	modelAllowed: ModelAllowed;
	/** A model was picked here and the menu closed. */
	onPicked: () => void;
	/** "More models and providers" was chosen, or the chip pressed while the tray is open: the tray opens or closes. */
	onToggleTray: () => void;
}

/** Its ref is the chip, which takes the focus back when the tray closes. */
export const StartModelMenu = forwardRef<HTMLButtonElement, StartModelMenuProps>(({ setup, model, text, trayOpen, trayId, busy, disabled, modelAllowed, onPicked, onToggleTray }, ref) => {
	const [open, setOpen] = useState(false);
	// "More models and providers" was chosen: the menu fades while the tray opens
	const [leaving, setLeaving] = useState(false);
	useEffect(() => {
		if (!leaving) return;
		const timer = setTimeout(() => setLeaving(false), FOLD_MS);
		return () => clearTimeout(timer);
	}, [leaving]);
	const slotRef = useRef<HTMLSpanElement>(null);
	const asked = model.pick(setup.providers, setup.ready, setup.unread);
	const rows = shortModels(setup, asked, modelAllowed);

	return (
		<span
			ref={slotRef}
			style={styles.slot}
			// the rows go with the menu, so Escape gives the focus back to the chip; the menu's keys reach here through its portal
			onKeyDown={(e) => {
				if (e.key === 'Escape' && open) slotRef.current?.querySelector('button')?.focus();
			}}
		>
			<ConnectChip
				ref={ref}
				text={text}
				open={trayOpen}
				expanded={trayOpen || open}
				trayId={trayId}
				ready
				busy={busy}
				disabled={disabled}
				onToggle={() => {
					if (trayOpen) onToggleTray();
					else setOpen(!open);
				}}
			/>
			<AnchoredPopup
				anchorRef={slotRef}
				open={((open && !trayOpen) || leaving) && !disabled}
				onClose={() => {
					setOpen(false);
					setLeaving(false);
				}}
				placement="below"
				align="end"
				style={leaving ? { ...styles.popup, ...styles.leaving } : styles.popup}
			>
				{rows.map((row) => (
					<PopupRow
						key={`${row.choice.provider}/${row.choice.model}`}
						onClick={() => {
							model.set(row.choice);
							setOpen(false);
							onPicked();
						}}
					>
						<span style={styles.check}>{row.current && <Check size={14} />}</span>
						<span style={styles.title}>{row.title}</span>
						<span style={styles.provider}>{row.provider}</span>
					</PopupRow>
				))}
				<div ref={fadeMenu} style={styles.more}>
					<PopupRow
						onClick={() => {
							setOpen(false);
							setLeaving(!reducedMotion());
							onToggleTray();
						}}
					>
						<span style={styles.check} />
						<span style={styles.title}>{MORE_MODELS}</span>
					</PopupRow>
				</div>
			</AnchoredPopup>
		</span>
	);
});
StartModelMenu.displayName = 'StartModelMenu';
