// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * LatestPublish — publishes a status that takes a moment to build, so that
 * the last thing published is the status as it was when last asked for.
 *
 * A status is built from several reads, and a second change can arrive while
 * the first is still being built. Two things then went wrong together: the
 * later change was judged against what had been PUBLISHED, which the build
 * still on its way had not yet changed, so it was taken for no change and
 * built nothing; and the earlier build then published its older reading as
 * the last word (a refused credential shown for a session that had since
 * connected).
 *
 * Here every build has a number. A build that a later one has overtaken
 * publishes nothing, and a change is never taken for "no change" while a
 * build is on its way.
 */
export class LatestPublish<T> {
	/** The number of the build started last, and of the one published last. */
	private started = 0;
	private published = 0;
	/** The key of what was published last; null before anything was. */
	private lastKey: string | null = null;

	/**
	 * @param build - Reads the status as it is now.
	 * @param keyOf - The part of a status that {@link refreshIfChanged} compares.
	 * @param publish - Sends a status out.
	 */
	constructor(
		private readonly build: () => Promise<T>,
		private readonly keyOf: (status: T) => string,
		private readonly publish: (status: T) => void
	) {}

	/** Build the status and publish it, unless a later build has started by then. */
	refresh(): void {
		const mine = ++this.started;
		void this.build().then((status) => {
			if (mine !== this.started) return;
			this.published = mine;
			this.lastKey = this.keyOf(status);
			this.publish(status);
		});
	}

	/**
	 * Build and publish when `key` is not what was published last, or when a
	 * build is still on its way (what it will publish is not known yet, so
	 * nothing can be called unchanged).
	 *
	 * @param key - The key of the status as it is now.
	 */
	refreshIfChanged(key: string): void {
		if (this.published !== this.started || key !== this.lastKey) this.refresh();
	}
}
