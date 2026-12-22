// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * FindField: the Desktop's search field. A soft rounded field with a search
 * icon; focused, it turns white with a ring. On a phone it is a round icon
 * that opens into a field on focus, and stays open while it holds text.
 */

import React, { useState } from 'react';
import { Search } from 'lucide-react';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-find';

const C = {
	root: 'rr-dk-find',
	compact: 'is-compact',
	focus: 'is-focus',
	open: 'is-open',
	link: 'rr-dk-find-link',
} as const;

const CSS = [
	`.${C.root}{display:flex;align-items:center;width:240px;height:36px;margin:0;padding:0 10px;box-sizing:border-box;border-radius:8px;background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-secondary);font-family:var(--rr-font-family);transition:background-color .15s,box-shadow .15s}`,
	`.${C.root}>svg{flex:none;margin-right:8px}`,
	`.${C.root}.${C.focus}{background:var(--k-tile,#fff);box-shadow:0 0 0 2px var(--rr-border-focus,#0089b8);color:var(--rr-text-primary)}`,
	`.${C.root} input{flex:1;min-width:0;height:100%;margin:0;padding:0;border:0;outline:0;border-radius:0;background:none;box-shadow:none;color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:400;line-height:1.5;-webkit-appearance:none;-moz-appearance:none;appearance:none}`,
	`.${C.root} input::-webkit-input-placeholder{color:var(--rr-text-secondary);opacity:1}`,
	`.${C.root} input::-moz-placeholder{color:var(--rr-text-secondary);opacity:1}`,
	`.${C.root} input::placeholder{color:var(--rr-text-secondary);opacity:1}`,
	`.${C.root} input::-webkit-search-cancel-button,.${C.root} input::-webkit-search-decoration{display:none;-webkit-appearance:none}`,
	`.${C.root}.${C.compact}{width:40px;height:40px;padding:0 12px;overflow:hidden;cursor:pointer;transition:width .2s cubic-bezier(.2,.8,.2,1),background-color .15s,box-shadow .15s}`,
	`.${C.root}.${C.compact}>svg{margin-right:8px}`,
	`.${C.root}.${C.compact}.${C.open}{width:240px;width:calc(100vw - 150px);max-width:240px;cursor:text}`,
	`.${C.link}{display:inline;margin:0;padding:0;border:0;border-radius:0;background:transparent;color:inherit;font:inherit;text-decoration:underline;-webkit-text-decoration-color:var(--k-line-2,rgba(10,10,10,.2));text-decoration-color:var(--k-line-2,rgba(10,10,10,.2));text-underline-offset:3px;cursor:pointer;outline:none}`,
	`.${C.link}:hover{-webkit-text-decoration-color:currentColor;text-decoration-color:currentColor}`,
	`[data-rr-kbd] .${C.link}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`@media (prefers-reduced-motion:reduce){.${C.root}.${C.compact}{transition:background-color .15s,box-shadow .15s}}`,
].join('');

/** The class of the "Search the Catalog" link in the line when nothing matches (its rules come with the field's). */
export const FIND_LINK = C.link;

/** Inject the field's stylesheet once per document. */
export function injectFindStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link FindField}. */
export interface FindFieldProps {
	/** The text in the field. */
	value: string;
	/** The text changed. */
	onChange: (text: string) => void;
	/** Keys in the field (Enter, Escape). */
	onKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => void;
	/** A phone: the icon that opens into a field. */
	compact?: boolean;
}

/**
 * The search field.
 *
 * @param props - See {@link FindFieldProps}.
 * @returns The field.
 */
export function FindField({ value, onChange, onKeyDown, compact = false }: FindFieldProps): React.ReactElement {
	injectFindStyles();
	const [focused, setFocused] = useState(false);
	const classes: string[] = [C.root];
	if (compact) classes.push(C.compact);
	if (focused) classes.push(C.focus);
	if (compact && (focused || value !== '')) classes.push(C.open);
	return (
		<label className={classes.join(' ')} data-rr-find="">
			<Search size={15} aria-hidden="true" />
			<input
				type="search"
				aria-label="Search Desktop"
				placeholder={compact ? 'Search' : 'Search Desktop'}
				autoComplete="off"
				spellCheck={false}
				value={value}
				onChange={(e) => onChange(e.target.value)}
				onKeyDown={onKeyDown}
				onFocus={() => setFocused(true)}
				onBlur={() => setFocused(false)}
			/>
		</label>
	);
}
