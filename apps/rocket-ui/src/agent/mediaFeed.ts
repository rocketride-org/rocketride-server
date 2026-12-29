// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The person's media settings for every agent chat and start screen in the page (AgentHost.media): the node
 * and model of each media kind (none: the kind is off), read from the workspace settings RocketApp pushes on
 * each change, and written back through the workspace, so the settings stay the one source.
 */

import { MEDIA_KINDS, mediaSettingText, parseMediaSetting, type MediaChoice, type MediaKind, type MediaSettings } from 'shared/modules/agent/model';
import type { MediaSettingsStore } from 'shared/modules/agent/host';
import { AGENT_MEDIA_KEYS } from 'shared/tools/toolSettings';

/** Whether two settings of a kind are the same choice. */
function sameSetting(a: MediaChoice | undefined, b: MediaChoice | undefined): boolean {
	if (a === undefined || b === undefined) return a === b;
	return a.service === b.service && a.model === b.model;
}

/** The media settings as the workspace settings hold them, one key per kind; anything unreadable is no setting. */
export class MediaFeed implements MediaSettingsStore {
	private settings: MediaSettings = {};
	private readonly listeners = new Set<() => void>();

	/**
	 * @param writeSetting - Writes one workspace setting, or resets it to its default (undefined); the stored value comes back through the next push.
	 */
	constructor(private readonly writeSetting: (key: string, value: string | undefined) => void) {}

	/** The settings as they stand: the same object until one changes. */
	readonly read = (): MediaSettings => this.settings;

	/** Hears each change; returns the unsubscribe. */
	readonly subscribe = (listener: () => void): (() => void) => {
		this.listeners.add(listener);
		return () => {
			this.listeners.delete(listener);
		};
	};

	/**
	 * Writes one kind's node and model to the workspace settings, or clears it (undefined: the default, so no value
	 * is stored). The feed takes it at once, so what runs next (the turn a model chosen for the agent's ask carries
	 * on) reads it before the workspace's push brings it back; that push, holding the same, tells no one again.
	 */
	readonly write = (kind: MediaKind, setting: MediaChoice | undefined): void => {
		const next: Partial<Record<MediaKind, MediaChoice>> = { ...this.settings };
		if (setting) next[kind] = setting;
		else delete next[kind];
		this.take(next);
		this.writeSetting(AGENT_MEDIA_KEYS[kind], setting ? mediaSettingText(setting) : undefined);
	};

	/** Takes the settings as they now stand; unchanged settings tell no one, so RocketApp may push on every change. */
	push(raw: Readonly<Record<string, unknown>>): void {
		const next: Partial<Record<MediaKind, MediaChoice>> = {};
		for (const kind of MEDIA_KINDS) {
			const setting = parseMediaSetting(raw[AGENT_MEDIA_KEYS[kind]]);
			if (setting !== undefined) next[kind] = setting;
		}
		this.take(next);
	}

	/** Holds the settings and tells every listener, unless they are the same as held. */
	private take(next: MediaSettings): void {
		if (MEDIA_KINDS.every((kind) => sameSetting(next[kind], this.settings[kind]))) return;
		this.settings = next;
		for (const listener of [...this.listeners]) listener();
	}
}
