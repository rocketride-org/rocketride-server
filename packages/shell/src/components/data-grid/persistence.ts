// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DataGrid layout persistence — the storage contract behind Tabulator's
 * persistence module.
 *
 * Tabulator persists layout state (column widths / order / visibility, sort,
 * page size) through a SYNCHRONOUS reader/writer pair;
 * {@link IDataGridPersistence} is that contract plus `clear` for the grid's
 * "Reset layout" action.
 *
 * Views do NOT wire an adapter themselves. Whenever a DataGrid has a
 * `tableId` and no explicit `persistence` prop, it defaults to the
 * message-channel adapter (see gridConfigChannel.ts): the grid speaks a tiny
 * CustomEvent protocol and whatever host is present answers it — the web
 * shell from the active app's workspace prefs, the VSCode webview from the
 * extension host's project workspaceState; with no bridge listening the grid
 * simply renders its declared defaults. The `persistence` prop remains only
 * as an override for hosts that need a custom store.
 */

// =============================================================================
// TYPES
// =============================================================================

/** Persisted layout blobs for one table, keyed by Tabulator persistence type. */
export type DataGridLayout = Record<string, unknown>;

/**
 * Storage adapter consumed by {@link DataGrid}. Implementations must be
 * synchronous on `read` (Tabulator's persistence reader is sync).
 */
export interface IDataGridPersistence {
	/**
	 * Read one persisted blob.
	 *
	 * @param tableId - The grid's stable persistence key.
	 * @param type - Tabulator persistence type ('sort' | 'columns' | 'page' ...).
	 * @returns The stored blob, or false when nothing is stored.
	 */
	read(tableId: string, type: string): unknown | false;

	/**
	 * Write one persisted blob.
	 *
	 * @param tableId - The grid's stable persistence key.
	 * @param type - Tabulator persistence type.
	 * @param data - The blob Tabulator wants stored (persisted verbatim).
	 */
	write(tableId: string, type: string, data: unknown): void;

	/**
	 * Drop every persisted blob for one table (the "Reset layout" action).
	 *
	 * @param tableId - The grid's stable persistence key.
	 */
	clear(tableId: string): void;
}

// =============================================================================
// SAVING A LAYOUT TABULATOR MEASURED
// =============================================================================

/**
 * Save one blob Tabulator asks to persist, unless it is a column layout
 * measured with no width to measure.
 *
 * Tabulator saves the column widths after EVERY layout, not only after a
 * user's resize. A grid laid out inside a display:none panel measures 0
 * wide and crushes every column to its minimum; saved, that became the
 * user's layout, and a saved width is a fixed width, so the redraw at the
 * reveal could not heal it. Such a save is dropped and what is stored stays
 * as it was; the layout made at the reveal is saved as usual. Sort, page
 * and the other blobs do not depend on the width and are always saved.
 *
 * The limits: a layout already saved crushed stays as it is until Reset
 * layout (this stops new ones), and a layout measured at a small width that
 * is not zero (a panel part-way through opening) is saved like any other.
 *
 * The container is taken whole, not its width, so the caller decides
 * nothing: a grid whose container is gone counts as having no width.
 *
 * @internal Used by DataGrid's Tabulator writer; not exported from the barrel.
 *
 * @param persistence - The grid's store.
 * @param tableId - The grid's stable persistence key.
 * @param type - Tabulator persistence type ('sort' | 'columns' | 'page' ...).
 * @param data - The blob Tabulator wants stored.
 * @param container - The grid's container element at the time of the save (its `clientWidth` is read), or null when it is gone.
 */
export function writeMeasuredLayout(persistence: IDataGridPersistence, tableId: string, type: string, data: unknown, container: Pick<HTMLElement, 'clientWidth'> | null): void {
	if (type === 'columns' && (container?.clientWidth ?? 0) <= 0) return;
	persistence.write(tableId, type, data);
}

// =============================================================================
// WORKSPACE ADAPTER
// =============================================================================

/** Shape of the `tableLayouts` map stored under workspace prefs. */
type TableLayoutsMap = Record<string, DataGridLayout>;

/** Prefs key holding every grid layout for the hosting app. */
const PREFS_KEY = 'tableLayouts';

/**
 * Create an {@link IDataGridPersistence} backed by workspace prefs
 * (`prefs.tableLayouts[tableId][type]`).
 *
 * The adapter seeds an in-memory cache from the live prefs at creation and
 * funnels every write through it, so concurrent writes from multiple grids in
 * the same view are last-writer-safe; the workspace store's own debounce
 * batches the disk writes.
 *
 * @internal Not exported from the package barrel. Views rely on the
 * tableId-default message adapter instead (gridConfigChannel.ts); the web
 * shell's WorkspaceProvider bridge inlines these prefs semantics on the host
 * side of that channel. Retained for direct-path import by a host that needs
 * a prefs-backed adapter as an explicit `persistence` override.
 *
 * @param getPrefs - Getter over the LIVE workspace prefs object (use a ref).
 * @param updatePrefs - The workspace `updatePrefs` patch function.
 * @returns A persistence adapter to pass to one or more DataGrids in a view.
 */
export function createWorkspaceGridPersistence(
	getPrefs: () => Record<string, unknown>,
	updatePrefs: (patch: Record<string, unknown>) => void,
): IDataGridPersistence {
	// Seed the cache from whatever the store has hydrated; clone one level so
	// grid writes never mutate the store's own object graph in place.
	const stored = getPrefs()[PREFS_KEY];
	const cache: TableLayoutsMap = {};
	if (stored && typeof stored === 'object') {
		for (const [id, layout] of Object.entries(stored as TableLayoutsMap)) {
			cache[id] = { ...layout };
		}
	}

	/** Push the whole cached map back through the workspace store. */
	const flush = (): void => {
		updatePrefs({ [PREFS_KEY]: { ...cache } });
	};

	return {
		read(tableId: string, type: string): unknown | false {
			// Prefer the cache (has this session's writes); fall back to false so
			// Tabulator applies its defaults for anything never persisted.
			const layout = cache[tableId];
			if (!layout || !(type in layout)) return false;
			return layout[type];
		},

		write(tableId: string, type: string, data: unknown): void {
			// Merge into the per-table blob, then persist the full map.
			cache[tableId] = { ...cache[tableId], [type]: data };
			flush();
		},

		clear(tableId: string): void {
			// Remove the table's entry entirely — the next build sees defaults.
			delete cache[tableId];
			flush();
		},
	};
}

/**
 * Copies a stored layout: its lists and plain objects are new, and any other
 * value (a custom store may keep more than JSON holds) is passed on as it is.
 *
 * @param value - The layout as the store answered it.
 * @returns The copy, for Tabulator to write into.
 */
export function copyLayout(value: unknown): unknown {
	if (Array.isArray(value)) return value.map(copyLayout);
	if (value === null || typeof value !== 'object' || Object.getPrototypeOf(value) !== Object.prototype) return value;
	return Object.fromEntries(Object.entries(value).map(([key, child]) => [key, copyLayout(child)]));
}
