// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Fake Tabulator rows for the row keyboard tests (test-only, not exported).

/** A row element: counts focus calls (with their options). */
export function fakeElement() {
	return {
		tabIndex: 0,
		focused: [] as unknown[],
		focus(options?: { preventScroll?: boolean }): void {
			this.focused.push(options);
		},
	};
}

/** A row keyed `key` and its element, counting scrolls. */
export function fakeRow(key: unknown) {
	const el = fakeElement();
	const row = {
		el,
		key,
		scrolled: 0,
		getElement: () => el,
		getIndex: () => key,
		getData: () => ({ id: key }),
		scrollTo(): Promise<void> {
			row.scrolled++;
			return Promise.resolve();
		},
	};
	return row;
}

export type FakeRow = ReturnType<typeof fakeRow>;

export const fakeRows = (...keys: unknown[]): FakeRow[] => keys.map((key) => fakeRow(key));
