// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import type { ReactElement } from 'react';

/**
 * Points on two axes (outline), for connections and empty states. Fills the
 * slot the caller sizes, like the Bx* set.
 *
 * @returns The SVG element.
 */
export function VectorIcon(): ReactElement {
	return (
		<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" style={{ width: '100%', height: '100%', display: 'block' }} aria-hidden="true">
			<path d="M4.5 3.5v16h16" />
			<circle cx="9.5" cy="14" r="1.7" />
			<circle cx="13" cy="8.2" r="1.7" />
			<circle cx="17.8" cy="12" r="1.7" />
		</svg>
	);
}
