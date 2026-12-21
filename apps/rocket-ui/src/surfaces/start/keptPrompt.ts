// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's prompt while no model can answer it: kept, not sent, and sent once a model is connected.
 * It is kept per conversation for the page's lifetime, so a Coder/Builder switch or a layout remount finds it.
 */

/** The prompt each conversation keeps, by session id. */
const keptBySession = new Map<string, string>();

export class KeptPrompt {
	constructor(
		private readonly sessionId: string,
		private readonly send: (text: string) => void
	) {}

	/** The prompt waiting for a model, or null. */
	get text(): string | null {
		return keptBySession.get(this.sessionId) ?? null;
	}

	/** Keeps `text`, or drops what was kept. */
	private keep(text: string | null): void {
		if (text === null) keptBySession.delete(this.sessionId);
		else keptBySession.set(this.sessionId, text);
	}

	/** Start or Enter with the trimmed text: 'sent' when it went out, 'kept' when it waits for a model, 'empty' when there was nothing. */
	submit(text: string, ready: boolean): 'sent' | 'kept' | 'empty' {
		if (!text) return 'empty';
		if (ready) {
			this.keep(null);
			this.send(text);
			return 'sent';
		}
		this.keep(text);
		return 'kept';
	}

	/** The box changed after a prompt was kept: its trimmed text is what goes out, and an empty box sends nothing. */
	edited(text: string): void {
		if (this.text === null) return;
		this.keep(text || null);
	}

	/** The box was filled with something else (a starting point): nothing waits any more, and nothing goes out on connect. */
	drop(): void {
		this.keep(null);
	}

	/** A model became ready: the kept prompt goes out, once; returns it, or null when none was kept. */
	ready(): string | null {
		const text = this.text;
		if (text === null) return null;
		this.keep(null);
		this.send(text);
		return text;
	}
}
