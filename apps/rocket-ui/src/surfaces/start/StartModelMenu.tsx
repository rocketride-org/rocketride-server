// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's model menu: the model a first turn asks and the default of each provider that can answer
 * now, with "More models" opening the conversation's own picker.
 */

import React, { useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { AnchoredPopup, Button, commonStyles, PopupRow } from 'shell';
import type { AgentStartModel } from 'shared/modules/agent/host';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { shortModels } from './shortModels';

const styles: Record<string, CSSProperties> = {
	slot: { position: 'relative', display: 'inline-flex', flexShrink: 0 },
	// the conversation's picker, unseen under the button: its own menu, drawn in the popup layer, opens from here
	picker: { position: 'absolute', top: 0, left: 0, visibility: 'hidden', pointerEvents: 'none' },
	label: { ...commonStyles.textEllipsis, maxWidth: 160 },
	popup: { ...commonStyles.popupMenu, width: 280, boxSizing: 'border-box' },
	check: { display: 'flex', flexShrink: 0, width: 14 },
	title: { ...commonStyles.textEllipsis, flex: 1, minWidth: 0 },
	provider: { flexShrink: 0, fontSize: 12, color: 'var(--rr-text-secondary)' },
	more: { marginTop: 4, paddingTop: 4, borderTop: '1px solid var(--rr-border)' },
};

export interface StartModelMenuProps {
	setup: ModelSetup;
	model: AgentStartModel;
	disabled: boolean;
	/** A model was picked here and the menu closed. */
	onPicked: () => void;
}

export const StartModelMenu: React.FC<StartModelMenuProps> = ({ setup, model, disabled, onPicked }) => {
	const [open, setOpen] = useState(false);
	const slotRef = useRef<HTMLSpanElement>(null);
	const pickerRef = useRef<HTMLSpanElement>(null);
	const asked = model.pick(setup.providers, setup.ready, setup.unread);
	const rows = shortModels(setup, asked);
	const current = rows.find((row) => row.current);

	const openPicker = (): void => {
		setOpen(false);
		// the focus goes back to this button when that menu closes: its own is unseen
		slotRef.current?.querySelector<HTMLElement>(':scope > button')?.focus();
		pickerRef.current?.querySelector('button')?.click();
	};

	return (
		<span ref={slotRef} style={styles.slot}>
			<span ref={pickerRef} style={styles.picker} aria-hidden>
				{model.picker}
			</span>
			<Button variant="ghost" small disabled={disabled} ariaExpanded={open} title="The model this chat uses" onClick={() => setOpen(!open)}>
				<span style={styles.label}>{current?.title ?? 'Model'}</span>
				<ChevronDown size={12} />
			</Button>
			<AnchoredPopup anchorRef={slotRef} open={open && !disabled} onClose={() => setOpen(false)} placement="below" align="end" style={styles.popup}>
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
				<div style={styles.more}>
					<PopupRow onClick={openPicker}>
						<span style={styles.check} />
						<span style={styles.title}>More models</span>
					</PopupRow>
				</div>
			</AnchoredPopup>
		</span>
	);
};
