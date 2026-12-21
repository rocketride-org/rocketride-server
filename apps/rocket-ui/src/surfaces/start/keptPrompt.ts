// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The start screen's prompt while no model can answer it. The box is never blocked: a prompt sent
 * before a model is connected is kept, not sent, and goes out by itself the moment one is connected.
 * A prompt kept while the screen still draws is sent once; editing the box after it was kept replaces
 * it, and clearing the box drops it.
 *
 * What is kept is the conversation's, not the screen's: it is held per conversation for the page's
 * lifetime, so a Coder / Builder switch or a layout change that draws the start screen again finds it
 * still waiting.
 */

/** The prompt each conversation keeps, by session id. */
const keptBySession = new Map<string, string>();

export class KeptPrompt {
	/**
	 * @param sessionId - The conversation whose prompt this is.
	 * @param send - Sends a prompt as the conversation's first message.
	 */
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

	/**
	 * A press of the start button, or Enter.
	 *
	 * @param text - The box's text, trimmed by the caller.
	 * @param ready - Whether a model can answer now.
	 * @returns 'sent' when it went out, 'kept' when it waits for a model, 'empty' when there was nothing to send.
	 */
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

	/**
	 * The box changed after a prompt was kept: what it holds now is what goes out, and an empty box
	 * sends nothing.
	 *
	 * @param text - The box's text, trimmed by the caller.
	 */
	edited(text: string): void {
		if (this.text === null) return;
		this.keep(text || null);
	}

	/** The box was filled with something else (a starting point): nothing waits any more, and nothing goes out on connect. */
	drop(): void {
		this.keep(null);
	}

	/**
	 * A model became ready: the kept prompt goes out, once.
	 *
	 * @returns The prompt that was sent, or null when none was kept.
	 */
	ready(): string | null {
		const text = this.text;
		if (text === null) return null;
		this.keep(null);
		this.send(text);
		return text;
	}
}
