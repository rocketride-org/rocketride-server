// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * LatestOnly — tells the answer to the question asked last from the answers
 * to the ones asked before it.
 *
 * A page that asks the host the same question again when something changes
 * (the connection, the server) can get the answers back in any order. Each
 * question takes a ticket; when its answer arrives, the ticket says whether a
 * later question has been asked since, in which case the answer is about a
 * state that is gone and is dropped.
 */
export class LatestOnly {
	/** The number of the question asked last. */
	private asked = 0;

	/**
	 * Ask a question.
	 *
	 * @returns Says, when the answer arrives, whether it is still the answer to the question asked last.
	 */
	begin(): () => boolean {
		const mine = ++this.asked;
		return () => mine === this.asked;
	}

	/** No answer still on its way is wanted (the page is going away). */
	end(): void {
		this.asked += 1;
	}
}
