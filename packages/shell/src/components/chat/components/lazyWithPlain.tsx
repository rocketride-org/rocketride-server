// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import React, { Suspense, lazy, useState } from 'react';

/**
 * A part loaded on demand, with a plain version shown while it loads and kept if it cannot.
 * React.lazy remembers its first answer, so a failed load makes a new one for the next mount to try.
 *
 * @param load - The dynamic import.
 * @param Plain - The plain version, given the same props.
 * @returns The component to render.
 */
export function lazyWithPlain<P extends object>(load: () => Promise<{ default: React.ComponentType<P> }>, Plain: React.ComponentType<P>): React.FC<P> {
	const attempt = () =>
		lazy<React.ComponentType<any>>(() =>
			load().catch(() => {
				current = attempt();
				return { default: Plain };
			})
		);
	let current = attempt();
	return function LazyWithPlain(props: P) {
		const [Part] = useState(() => current);
		return (
			<Suspense fallback={<Plain {...props} />}>
				<Part {...props} />
			</Suspense>
		);
	};
}
