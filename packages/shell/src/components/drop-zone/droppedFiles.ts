// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Folder traversal for {@link DropZone}: turns what a drop carries (loose
 * files and whole folders) into one flat list of files, each with its path
 * relative to the drop.
 *
 * Browsers expose dropped folders only through the non-standard entries API
 * (`DataTransferItem.webkitGetAsEntry`). The entry types below are structural
 * so the walk runs against fakes in tests and against the DOM's
 * `FileSystemEntry` objects in the browser.
 */

// =============================================================================
// TYPES
// =============================================================================

/** A file delivered by a {@link DropZone}, with where it sat in the drop. */
export interface IDroppedFile {
	/** The file itself. */
	file: File;
	/** Its path relative to the drop, `/`-separated: `report.pdf` for a loose file, `docs/img/logo.png` inside a dropped folder. */
	path: string;
}

/** The parts of a `FileSystemEntry` the walk reads. */
export interface IDropEntry {
	name: string;
	isFile: boolean;
	isDirectory: boolean;
}

interface IDropFileEntry extends IDropEntry {
	file(success: (file: File) => void, error?: (err: unknown) => void): void;
}

interface IDropDirectoryEntry extends IDropEntry {
	createReader(): { readEntries(success: (entries: IDropEntry[]) => void, error?: (err: unknown) => void): void };
}

/** The parts of a `DataTransfer` the collection reads. */
export interface IDropData {
	items?: ArrayLike<{ kind: string; webkitGetAsEntry?(): IDropEntry | null; getAsFile(): File | null }>;
	files: ArrayLike<File>;
}

// =============================================================================
// COLLECT
// =============================================================================

/**
 * Takes the entries out of a drop. Call it inside the drop handler, before
 * any `await`: the browser empties `items` once the event returns.
 *
 * @param data - The drop's `DataTransfer`.
 * @returns One entry per dropped item, or a plain File where the browser gives no entry.
 */
export function collectDropSources(data: IDropData): Array<IDropEntry | File> {
	const items = data.items;
	if (!items || items.length === 0 || typeof items[0].webkitGetAsEntry !== 'function') return Array.from(data.files);
	const sources: Array<IDropEntry | File> = [];
	for (let i = 0; i < items.length; i++) {
		const item = items[i];
		if (item.kind !== 'file') continue;
		const source = item.webkitGetAsEntry?.() ?? item.getAsFile();
		if (source) sources.push(source);
	}
	return sources;
}

// =============================================================================
// WALK
// =============================================================================

const isEntry = (source: IDropEntry | File): source is IDropEntry => typeof (source as IDropEntry).isDirectory === 'boolean';

const readFile = (entry: IDropFileEntry): Promise<File> => new Promise((resolve, reject) => entry.file(resolve, reject));

/**
 * Reads every child of a folder; `readEntries` hands them out in batches and
 * ends with an empty one. A failed read, reported or thrown, keeps what came
 * before it, so the walk never rejects.
 */
async function readChildren(entry: IDropDirectoryEntry): Promise<IDropEntry[]> {
	const children: IDropEntry[] = [];
	try {
		const reader = entry.createReader();
		for (;;) {
			const batch = await new Promise<IDropEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
			if (batch.length === 0) break;
			children.push(...batch);
		}
	} catch {
		// The browser refused the folder, or the rest of it: keep what was read.
	}
	return children;
}

async function walkEntry(entry: IDropEntry, path: string, out: IDroppedFile[]): Promise<void> {
	if (entry.isFile) {
		const file = await readFile(entry as IDropFileEntry).catch(() => null);
		if (file) out.push({ file, path });
	} else if (entry.isDirectory) {
		for (const child of await readChildren(entry as IDropDirectoryEntry)) {
			await walkEntry(child, `${path}/${child.name}`, out);
		}
	}
}

/**
 * Walks dropped entries one at a time, depth first, into a flat file list in
 * drop order. A file or folder the browser refuses to read is skipped; the
 * walk itself never rejects.
 *
 * @param sources - What {@link collectDropSources} returned.
 * @returns Every file in the drop, with its relative path.
 */
export async function walkDropSources(sources: Array<IDropEntry | File>): Promise<IDroppedFile[]> {
	const out: IDroppedFile[] = [];
	for (const source of sources) {
		if (isEntry(source)) await walkEntry(source, source.name, out);
		else out.push({ file: source, path: source.name });
	}
	return out;
}

/**
 * Maps a picked file list to {@link IDroppedFile}s.
 *
 * @param files - The picker's files.
 * @returns Each file with its relative path when the browser gives one, else its name.
 */
export function droppedFilesFromList(files: ArrayLike<File>): IDroppedFile[] {
	return Array.from(files, (file) => ({ file, path: file.webkitRelativePath || file.name }));
}
