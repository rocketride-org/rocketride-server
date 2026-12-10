// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DropZone — the platform's stock dashed file-drop target.
 *
 * A centred dashed panel with a plus glyph, a title, and an optional hint. Files
 * dropped onto it are forwarded via `onFiles`. While a drag is over the target
 * the dashed border highlights with the brand colour. Clicking the target (or
 * pressing Enter / Space while it is focused) opens the native file picker, so
 * keyboard, screen-reader, and touch users are not locked out of drop-only input.
 * A host that sets `onDroppedFiles` instead gets dropped folders walked into
 * their files, each with its path relative to the drop (see `droppedFiles.ts`).
 */

import React, { CSSProperties, DragEvent, KeyboardEvent, useEffect, useRef, useState } from 'react';
import { collectDropSources, droppedFilesFromList, walkDropSources, type IDroppedFile } from './droppedFiles';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link DropZone} component. */
export interface IDropZoneProps {
	/** Primary prompt, e.g. "Drop documents here to ingest". */
	title: string;
	/** Optional secondary hint, e.g. "Supports PDF, TXT, MD, HTML, CSV". */
	hint?: string;
	/** Fired with the dropped files. A dropped folder arrives as the browser gives it, not walked; use `onDroppedFiles` for its contents. */
	onFiles: (files: FileList) => void;
	/**
	 * Fired with every dropped or picked file, dropped folders walked into
	 * their files, each with its path relative to the drop. When set it
	 * replaces `onFiles`, which is then never called. The picker selects
	 * files only, so a folder arrives by drop alone. A drop that yields no
	 * file (an empty folder, or nothing the browser would read) fires nothing.
	 */
	onDroppedFiles?: (files: IDroppedFile[]) => void;
	/**
	 * The slim one-row variant: an upload mark, the title and the hint on one
	 * line, for a drop bar pinned under a thread.
	 */
	compact?: boolean;
	/** Draws the drag highlight from outside, e.g. while files are dragged over the window. */
	highlighted?: boolean;
	/**
	 * When true, the target takes the focus once when it mounts, so Enter or
	 * Space opens the file chooser without a click first.
	 */
	autoFocus?: boolean;
}

// =============================================================================
// STYLES
// =============================================================================

/**
 * The dashed border's colour: brand while a drag is over the target, the
 * focus colour while it holds the keyboard focus, else the resting border.
 *
 * @param dragging - Whether a drag is over the target (or highlighted from outside).
 * @param focused - Whether the target holds the focus.
 * @returns The CSS colour.
 */
const borderColor = (dragging: boolean, focused: boolean): string => (dragging ? 'var(--rr-brand)' : focused ? 'var(--rr-border-focus)' : 'var(--rr-border-hover)');

const styles = {
	// Dashed panel; the border highlights to brand while dragging over.
	zone: (dragging: boolean, focused: boolean): CSSProperties => ({
		border: `2px dashed ${borderColor(dragging, focused)}`,
		borderRadius: 10,
		padding: '34px 24px',
		textAlign: 'center',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
	}),

	// Hidden file input backing the click-to-browse fallback.
	input: {
		display: 'none',
	} as CSSProperties,

	plus: {
		fontSize: 26,
		color: 'var(--rr-text-disabled)',
		lineHeight: 1,
		marginBottom: 8,
	} as CSSProperties,

	title: {
		fontSize: 14.5,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	hint: {
		fontSize: 12.5,
		marginTop: 4,
	} as CSSProperties,

	// Compact variant: one dashed row, brand-tinted, the mark and the words centred.
	compactZone: (dragging: boolean, focused: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		gap: 10,
		border: `2px dashed ${borderColor(dragging, focused)}`,
		borderRadius: 12,
		padding: '12px 16px',
		backgroundColor: dragging ? 'var(--rr-bg-list-active)' : 'var(--rr-bg-paper)',
		color: dragging ? 'var(--rr-brand)' : 'var(--rr-text-secondary)',
		fontSize: 13,
		cursor: 'pointer',
		transition: 'border-color 0.15s, background-color 0.15s',
	}),

	compactArrow: {
		fontSize: 18,
		color: 'var(--rr-brand)',
		lineHeight: 1,
	} as CSSProperties,

	compactTitle: {
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	compactHint: {
		marginLeft: 4,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a dashed file-drop target.
 *
 * @param props - {@link IDropZoneProps}.
 * @returns The drop-zone element.
 */
export function DropZone({ title, hint, onFiles, onDroppedFiles, compact = false, highlighted = false, autoFocus = false }: IDropZoneProps): React.ReactElement {
	// Tracks whether a drag is currently over the target (drives the highlight).
	const [dragging, setDragging] = useState(false);
	// Tracks the keyboard focus (draws the focus border).
	const [focused, setFocused] = useState(false);
	// Hidden input powering click / keyboard file selection.
	const inputRef = useRef<HTMLInputElement>(null);
	// The target itself, for autoFocus.
	const zoneRef = useRef<HTMLDivElement>(null);
	// Whether autoFocus has already placed the focus (it does so once per mount).
	const autoFocusedRef = useRef(false);

	// Take the focus once, when asked to.
	useEffect(() => {
		if (!autoFocus || autoFocusedRef.current) return;
		autoFocusedRef.current = true;
		zoneRef.current?.focus();
	}, [autoFocus]);

	// Open the native picker (click-to-browse fallback).
	const openPicker = (): void => inputRef.current?.click();

	// Keyboard twin of the click: Enter / Space open the picker.
	const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>): void => {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			openPicker();
		}
	};

	// Prevent default so the browser allows a drop and show the highlight.
	const handleDragOver = (e: DragEvent<HTMLDivElement>): void => {
		e.preventDefault();
		setDragging(true);
	};

	// Clear the highlight when the drag leaves the target.
	const handleDragLeave = (e: DragEvent<HTMLDivElement>): void => {
		e.preventDefault();
		setDragging(false);
	};

	// Forward dropped files and clear the highlight.
	const handleDrop = (e: DragEvent<HTMLDivElement>): void => {
		e.preventDefault();
		setDragging(false);
		if (!e.dataTransfer) return;
		if (onDroppedFiles) {
			// The entries must be taken now: the browser empties the drop once this handler returns.
			const sources = collectDropSources(e.dataTransfer);
			void walkDropSources(sources).then((files) => {
				if (files.length > 0) onDroppedFiles(files);
			});
		} else if (e.dataTransfer.files.length > 0) {
			onFiles(e.dataTransfer.files);
		}
	};

	return (
		<div
			ref={zoneRef}
			style={compact ? styles.compactZone(dragging || highlighted, focused) : styles.zone(dragging || highlighted, focused)}
			onFocus={() => setFocused(true)}
			onBlur={() => setFocused(false)}
			onDragOver={handleDragOver}
			onDragLeave={handleDragLeave}
			onDrop={handleDrop}
			// Click-to-browse fallback: the whole target is a button that opens
			// the native picker, keyboard-operable via Enter / Space.
			role="button"
			tabIndex={0}
			aria-label={title}
			onClick={openPicker}
			onKeyDown={handleKeyDown}
		>
			<input
				ref={inputRef}
				type="file"
				multiple
				style={styles.input}
				onChange={(e) => {
					const picked = e.target.files;
					if (picked && picked.length > 0) {
						if (onDroppedFiles) onDroppedFiles(droppedFilesFromList(picked));
						else onFiles(picked);
					}
					// Reset so picking the same file again still fires onChange.
					e.target.value = '';
				}}
			/>
			{compact ? (
				<>
					<span style={styles.compactArrow}>&#8679;</span>
					<span>
						<span style={styles.compactTitle}>{title}</span>
						{hint && <span style={styles.compactHint}>{hint}</span>}
					</span>
				</>
			) : (
				<>
					<div style={styles.plus}>+</div>
					<div style={styles.title}>{title}</div>
					{hint && <div style={styles.hint}>{hint}</div>}
				</>
			)}
		</div>
	);
}
