// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's model slot in the prompt box: one chip (ConnectChip), in both states, that opens the tray
 * (ConnectTray) inside the box. The tray draws the conversation's model panel (shared ModelPanel, the one the
 * composer's model button opens): the pills for Coding, Image, Audio and Video; a provider menu; beside it the API
 * key and Connect, which adds the person's own connection under the type's standard name, or the button that opens
 * the connection screen for a provider a key alone cannot connect or a connection that cannot serve, or the
 * provider's models once it can answer. While the first turn's model cannot answer the chip says the one step
 * left; once it can, it names that model, and the tray changes it or sets the media models.
 */

import { forwardRef } from 'react';
import type { CSSProperties } from 'react';
import { ChevronDown } from 'lucide-react';
import { Button, commonStyles } from 'shell';
import type { AgentStartModel, MediaSettingsStore } from 'shared/modules/agent/host';
import type { ModelChoice } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { codingStart, fixButtonText, focusFirstIn } from 'shared/tools/agent/ModelPanel';
import { ModelTray } from 'shared/tools/agent/ModelTray';
import { modelTitle } from 'shared/tools/agent/PickerParts';
import { CONNECTING } from 'shared/tools/agent/ProviderKeyRow';

// =============================================================================
// TEXT
// =============================================================================

/** The chip's text when no one step would do it, and the tray's name. */
export const CONNECT_TITLE = 'Connect a model';

/**
 * The chip's text. "Connecting..." while a key is saved. Once the model the first turn asks can answer, that
 * model's title as its node names it. Else what the tray opens on, as one step (`Use <provider>` for a provider
 * that can answer, the fix of a connection its name finds that cannot), else "Connect a model".
 *
 * @param setup - What was read.
 * @param busy - A key is being saved.
 * @param asked - The model the first turn would ask (AgentStartModel.pick), when it has one.
 */
export function chipText(setup: ModelSetup, busy: boolean, asked: ModelChoice | undefined): string {
	if (busy) return CONNECTING;
	const answers = asked && setup.ready.find((provider) => provider.id === asked.provider);
	if (asked && answers) return modelTitle(answers.models, asked.model) ?? asked.model;
	const start = codingStart(setup.providers, asked?.provider);
	if (start?.connection?.ready) return `Use ${start.title}`;
	if (start?.connection) return fixButtonText(start);
	return CONNECT_TITLE;
}

// =============================================================================
// FOCUS
// =============================================================================

/** The tour's way in: presses the chip, or, when the tray is open (a press would close it), focuses its first control. */
export function openConnect(chip: HTMLElement): void {
	const tray = chip.getAttribute('aria-expanded') === 'true' ? document.getElementById(chip.getAttribute('aria-controls') ?? '') : null;
	if (tray) focusFirstIn(tray);
	else chip.click();
}

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	// a long step ("Open the Google API key connection…") or model title is cut, its whole text the chip's title
	chipText: { ...commonStyles.textEllipsis, maxWidth: 260 },
	chipIcon: { display: 'inline-flex' },
	// the tray's band in the prompt box, above its bottom row, under the box's rule (the chat's composer draws the same)
	trayRule: { paddingTop: 10, borderTop: '1px solid var(--rr-border)' },
};


// =============================================================================
// THE CHIP
// =============================================================================

export interface ConnectChipProps {
	text: string;
	open: boolean;
	trayId: string;
	/** The first turn's model can answer: the chip names it, drawn plain, so Start building is the thing to press. */
	ready: boolean;
	/** A key is being saved: a press does nothing (the chip keeps the focus: it is not disabled). */
	busy: boolean;
	disabled: boolean;
	onToggle: () => void;
}

/**
 * The model chip, in the prompt box's model slot: the shell Button, brand-outlined (secondary) while it is the one
 * step left, plain (ghost) once the model can answer. It carries the tour's connect anchor, marked once the model
 * is ready so the tour's connect stop leaves it out, and takes the focus back when the tray closes.
 */
export const ConnectChip = forwardRef<HTMLButtonElement, ConnectChipProps>(({ text, open, trayId, ready, busy, disabled, onToggle }, ref) => (
	<Button
		ref={ref}
		variant={ready ? 'ghost' : 'secondary'}
		data-rr-tour="builder-connect"
		{...(ready ? { 'data-rr-model-ready': '' } : {})}
		ariaExpanded={open}
		aria-controls={open ? trayId : undefined}
		aria-disabled={busy || undefined}
		disabled={disabled}
		title={text}
		onClick={() => {
			if (!busy) onToggle();
		}}
	>
		<span style={styles.chipText}>{text}</span>
		<span style={{ ...styles.chipIcon, transform: open ? 'rotate(180deg)' : undefined }}>
			<ChevronDown size={13} aria-hidden />
		</span>
	</Button>
));
ConnectChip.displayName = 'ConnectChip';

// =============================================================================
// THE TRAY
// =============================================================================

export interface ConnectTrayProps {
	id?: string;
	setup: ModelSetup;
	model: AgentStartModel;
	/** The person's media settings (AgentHost.media), which the panel follows and writes; undefined for a host that keeps none. */
	mediaStore: MediaSettingsStore | undefined;
	disabled: boolean;
	narrow?: boolean;
	/** The chat model was picked or connected (its provider's title): read the setup again. */
	onConnected: (provider: string) => void;
	/** A media model was picked or connected, or a media kind turned off: read the setup again, so the media nodes show as they are now. */
	onMediaPicked: () => void;
	/** A key starts being saved (true) or has been (false), even if the tray is gone by then. */
	onBusy?: (busy: boolean) => void;
	/** Escape: the tray asks to close (never while a key is saved). */
	onClose?: () => void;
}


/**
 * The connect tray: the shared model tray inside the prompt box, under the box's rule, on the model the first
 * turn would ask. Its ref is the tray itself (ModelTray), which the start screen focuses and reads the focus of.
 */
export const ConnectTray = forwardRef<HTMLElement, ConnectTrayProps>(({ id, setup, model, mediaStore, disabled, narrow = false, onConnected, onMediaPicked, onBusy, onClose }, ref) => (
	<div style={styles.trayRule}>
		<ModelTray
			ref={ref}
			id={id}
			label={CONNECT_TITLE}
			onClose={onClose}
			providers={setup.providers}
			media={setup.media}
			model={model.pick(setup.providers, setup.ready, setup.unread)}
			setModel={(choice) => model.set(choice)}
			mediaStore={mediaStore}
			disabled={disabled}
			narrow={narrow}
			onOpenConnection={(type, name, service) => model.openConnection(type, name, service)}
			onPicked={(kind, title) => (kind === 'coding' ? onConnected(title) : onMediaPicked())}
			onBusy={onBusy}
		/>
	</div>
));
ConnectTray.displayName = 'ConnectTray';
