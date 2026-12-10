// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// RETRYABLE LAZY — a lazy component whose failed load can be tried again
// =============================================================================
//
// React.lazy keeps a rejected import: every later render throws the same
// error and the loader is never called again. retry() swaps in a fresh lazy
// component, so the next render calls the loader once more.
// =============================================================================

import { lazy } from 'react';
import type { ComponentType, LazyExoticComponent } from 'react';

/** A lazy component and the way to load it again. */
export interface IRetryableLazy<P> {
	/** The current lazy component. */
	get(): LazyExoticComponent<ComponentType<P>>;
	/** Drop a failed load: the next render of get() loads again. */
	retry(): void;
}

/**
 * A lazy component that can be loaded again after a failure.
 *
 * @param load - The dynamic import.
 * @returns See {@link IRetryableLazy}.
 */
export function retryableLazy<P extends object>(load: () => Promise<{ default: ComponentType<P> }>): IRetryableLazy<P> {
	let current = lazy(load);
	return {
		get: () => current,
		retry: () => {
			current = lazy(load);
		},
	};
}
