// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Fake Tabulator rows for the row keyboard tests (test-only, not exported).

/** A row element: counts focus calls (with their options) and keeps attributes. */
export function fakeElement() {
	return {
		tabIndex: 0,
		focused: [] as unknown[],
		attrs: {} as Record<string, string>,
		focus(options?: { preventScroll?: boolean }): void {
			this.focused.push(options);
		},
		setAttribute(name: string, value: string): void {
			this.attrs[name] = value;
		},
	};
}

/** A row keyed `key`, its element and selection, counting scrolls. */
export function fakeRow(key: unknown, selected = false) {
	const el = fakeElement();
	const row = {
		el,
		key,
		selected,
		scrolled: 0,
		getElement: () => el,
		getIndex: () => key,
		getData: () => ({ id: key }),
		toggleSelect(): void {
			row.selected = !row.selected;
		},
		isSelected(): boolean {
			return row.selected;
		},
		scrollTo(): Promise<void> {
			row.scrolled++;
			return Promise.resolve();
		},
	};
	return row;
}

export type FakeRow = ReturnType<typeof fakeRow>;

export const fakeRows = (...keys: unknown[]): FakeRow[] => keys.map((key) => fakeRow(key));
