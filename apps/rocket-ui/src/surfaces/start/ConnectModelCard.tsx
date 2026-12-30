// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's model slot in the prompt box: one chip (ConnectChip), in both states, that opens the tray
 * (ConnectTray) inside the box. The tray runs the conversation's model panel (shared ModelPanel, the one the
 * composer's model button opens), drawn as two panes (ModelPanes): Coding, Image, Audio and Video on the left with
 * what each uses; the kind's providers on the right, and under the open one the API key and Connect, which adds the person's own connection under the type's standard name, or the button that opens
 * the connection screen for a provider a key alone cannot connect or a connection that cannot serve, or the
 * provider's models once it can answer. While the first turn's model cannot answer the chip says the one step
 * left; once it can, it names that model, and the tray changes it or sets the media models.
 */

import { forwardRef, useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { ChevronDown } from 'lucide-react';
import { Button, commonStyles } from 'shell';
import { builderMedia, builderProviders } from 'shared/modules/agent/connectModel';
import type { AgentStartModel, MediaSettingsStore } from 'shared/modules/agent/host';
import type { MediaKind, ModelChoice, ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import type { ModelKind } from 'shared/tools/agent/ModelPanel';
import { pastedKey } from 'shared/modules/agent/toolkits/common';
import { codingStart, fixButtonText, focusFirstIn } from 'shared/tools/agent/ModelPanel';
import { ModelTray } from 'shared/tools/agent/ModelTray';
import { modelTitle } from 'shared/tools/agent/PickerParts';
import { CONNECTING } from 'shared/tools/agent/ProviderKeyRow';
import { STAGE_IN } from '../mode/stageMotion';
import { ModelPanes } from './ModelPanes';
import { START_ARROW } from './startMotion';

// =============================================================================
// TEXT
// =============================================================================

/** The chip's text when no one step would do it, and the tray's name. */
export const CONNECT_TITLE = 'Connect a model';

// =============================================================================
// WHOSE KEY WAS PASTED
// =============================================================================

/** The connection types whose keys have a shape no other provider's have (`pastedKey`'s types). */
const OWN_SHAPE: ReadonlySet<string> = new Set(['anthropic', 'google', 'xai', 'perplexity']);

/** The connection type of the plain `sk-` shape, which other providers copy: a key of it is a guess, never a switch. */
const COPIED_SHAPE = 'openai';

/**
 * The provider other than `picked` that a pasted key looks like: `sure` when its shape is that provider's alone.
 * The tray's panel moves to a sure one with the key kept, and offers a guess ("Use OpenAI").
 */
export function keyOwner(providers: readonly ProviderOffer[], picked: ProviderOffer, key: string): { provider: ProviderOffer; sure: boolean } | undefined {
	const pasted = pastedKey(key);
	const type = pasted?.type;
	if (!type || type === picked.credentialType) return undefined;
	const sure = OWN_SHAPE.has(type);
	// step: the copied shape says something only against a provider whose own keys look different
	if (!sure && !(type === COPIED_SHAPE && OWN_SHAPE.has(picked.credentialType))) return undefined;
	// step: a key in one credential mode of its type (Google's API key) belongs to a provider whose node takes that mode
	const mode = pasted?.credentialMode;
	const provider = providers.find((candidate) => candidate.credentialType === type && (!mode || !candidate.credentialModes || candidate.credentialModes.includes(mode)));
	return provider && { provider, sure };
}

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
	const start = codingStart(builderProviders(setup.providers, asked?.provider), asked?.provider);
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
};

// =============================================================================
// THE CHIP
// =============================================================================

export interface ConnectChipProps {
	text: string;
	open: boolean;
	/** Whether the chip says it is expanded, when something other than the tray opens from it (the ready state's model menu); absent: `open`. */
	expanded?: boolean;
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
export const ConnectChip = forwardRef<HTMLButtonElement, ConnectChipProps>(({ text, open, expanded, trayId, ready, busy, disabled, onToggle }, ref) => (
	<Button
		ref={ref}
		variant={ready ? 'ghost' : 'secondary'}
		data-rr-tour="builder-connect"
		{...(ready ? { 'data-rr-model-ready': '' } : {})}
		ariaExpanded={expanded ?? open}
		aria-controls={open ? trayId : undefined}
		aria-disabled={busy || undefined}
		disabled={disabled}
		title={text}
		onClick={() => {
			if (!busy) onToggle();
		}}
	>
		{/* keyed: a new text is a new element, which fades in */}
		<span key={text} className={STAGE_IN} style={styles.chipText}>
			{text}
		</span>
		<span className={START_ARROW} style={{ transform: open ? 'rotate(180deg)' : undefined }}>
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
	/** The kinds lie in a row above the list. */
	narrow?: boolean;
	/** The prompt box's padding, which the tray reaches across. */
	bleed?: number;
	/** The chat model was picked or connected (its provider's title): read the setup again. */
	onConnected: (provider: string) => void;
	/** A media model was picked or connected, or a media kind turned off: read the setup again, so the media nodes show as they are now. */
	onMediaPicked: () => void;
	/** Opens on a media kind, for something that needs it, instead of Coding (ModelPanel's ask). */
	ask?: { readonly kind: MediaKind; readonly question: string };
	/** The kind shown (ModelPanel's onKind). */
	onKind?: (kind: ModelKind) => void;
	/** A key starts being saved (true) or has been (false), even if the tray is gone by then. */
	onBusy?: (busy: boolean) => void;
	/** Escape: the tray asks to close (never while a key is saved). */
	onClose?: () => void;
}

/** How long a kind says its choice was saved. */
const SAVED_MS = 2500;

/**
 * The connect tray: the shared model tray inside the prompt box, drawn as two panes (ModelPanes), on the model the
 * first turn would ask. A choice is kept the moment it is made, so its kind says so. Its ref is the tray itself
 * (ModelTray), which the start screen focuses and reads the focus of.
 */
export const ConnectTray = forwardRef<HTMLElement, ConnectTrayProps>(({ id, setup, model, mediaStore, disabled, narrow = false, bleed = 0, onConnected, onMediaPicked, ask, onKind, onBusy, onClose }, ref) => {
	const [saved, setSaved] = useState<{ kind: ModelKind; n: number; on: boolean } | null>(null);
	useEffect(() => {
		if (!saved?.on) return;
		const timer = setTimeout(() => setSaved({ ...saved, on: false }), SAVED_MS);
		return () => clearTimeout(timer);
	}, [saved]);
	const picked = model.pick(setup.providers, setup.ready, setup.unread);
	return (
		<div style={{ margin: `0 ${-bleed}px` }}>
			<ModelTray
				ref={ref}
				id={id}
				label={CONNECT_TITLE}
				onClose={onClose}
				providers={builderProviders(setup.providers, picked?.provider)}
				media={builderMedia(setup.media)}
				model={picked}
				setModel={(choice) => model.set(choice)}
				mediaStore={mediaStore}
				disabled={disabled}
				onOpenConnection={(type, name, service) => model.openConnection(type, name, service)}
				onPicked={(kind, title) => {
					setSaved((was) => ({ kind, n: (was?.n ?? 0) + 1, on: true }));
					if (kind === 'coding') onConnected(title);
					else onMediaPicked();
				}}
				ask={ask}
				onKind={onKind}
				onBusy={onBusy}
				keyOwner={keyOwner}
				pickMediaOnChoose
				layout={(view) => <ModelPanes view={view} saved={saved} narrow={narrow} />}
			/>
		</div>
	);
});
ConnectTray.displayName = 'ConnectTray';
