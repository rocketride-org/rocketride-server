// MIT License
//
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

/**
 * The shallow render the shell's node:test suites draw components with: the
 * runner has no DOM, so a component's function is called with a hook
 * dispatcher of its own, its element tree is walked, and the handlers it
 * wires are called as a click or a typed value would call them. Child
 * components are not drawn; their props are what the component gave them.
 *
 * Used ONLY by tests (never imported by product code).
 */

import React from 'react';

// =============================================================================
// THE SHALLOW RENDER
// =============================================================================

/**
 * React 18's hook dispatcher slot. A renderer fills it while a component
 * runs; the shallow render fills it with its own (the role
 * react-shallow-renderer plays, which this package does not depend on).
 *
 * REACT 18 ONLY: this reads React's private internals, which React 19
 * renamed (`__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE`,
 * its dispatcher at `H`). On that upgrade this renderer breaks and every
 * test below fails until it follows them.
 */
const DISPATCHER = (React as unknown as { __SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED: { ReactCurrentDispatcher: { current: unknown } } }).__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentDispatcher;

/** One component held across renders by the shallow render. */
export interface IShallow<P> {
	/**
	 * Draws it again (with new props, when given) until its state settles,
	 * running its effects after each pass.
	 *
	 * @param next - Props that changed.
	 * @returns The element tree it returned.
	 */
	render(next?: Partial<P>): React.ReactElement;
}

/** A state slot: its value and its stable setter. */
interface IStateSlot {
	value: unknown;
	set: (next: unknown) => void;
}

/**
 * Whether a hook's dependencies changed (absent ones always do).
 *
 * @param before - The last render's.
 * @param after - This render's.
 * @returns True when the hook runs again.
 */
function depsChanged(before: readonly unknown[] | undefined, after: readonly unknown[] | undefined): boolean {
	return !before || !after || before.length !== after.length || before.some((value, index) => !Object.is(value, after[index]));
}

/**
 * Holds a function component for shallow renders: its hooks keep their
 * state between renders, by call order, as React keeps them.
 *
 * @param component - The component.
 * @param initial - Its first props.
 * @returns The handle.
 */
export function shallow<P extends object>(component: (props: P) => React.ReactElement, initial: P): IShallow<P> {
	const slots: unknown[] = [];
	let cursor = 0;
	let props = initial;
	let dirty = false;
	let pending: Array<() => void> = [];

	/** An effect hook: runs after the render when its dependencies changed, after the last run's cleanup. */
	const effectHook = (effect: () => void | (() => void), deps?: readonly unknown[]): void => {
		const at = cursor++;
		const slot = (slots[at] ?? (slots[at] = { deps: undefined, cleanup: undefined, ran: false })) as { deps?: readonly unknown[]; cleanup?: () => void; ran: boolean };
		if (slot.ran && !depsChanged(slot.deps, deps)) return;
		slot.ran = true;
		slot.deps = deps;
		pending.push(() => {
			slot.cleanup?.();
			const cleanup = effect();
			slot.cleanup = typeof cleanup === 'function' ? cleanup : undefined;
		});
	};

	/** A memo hook: the factory's value, again only when its dependencies changed. */
	const memoHook = (factory: () => unknown, deps?: readonly unknown[]): unknown => {
		const at = cursor++;
		const slot = slots[at] as { deps?: readonly unknown[]; value: unknown } | undefined;
		if (slot && !depsChanged(slot.deps, deps)) return slot.value;
		const value = factory();
		slots[at] = { deps, value };
		return value;
	};

	const dispatcher = {
		useState(first: unknown): [unknown, (next: unknown) => void] {
			const at = cursor++;
			if (!(at in slots)) {
				const slot: IStateSlot = {
					value: typeof first === 'function' ? (first as () => unknown)() : first,
					set: (next) => {
						const value = typeof next === 'function' ? (next as (current: unknown) => unknown)(slot.value) : next;
						if (Object.is(value, slot.value)) return;
						slot.value = value;
						dirty = true;
					},
				};
				slots[at] = slot;
			}
			const slot = slots[at] as IStateSlot;
			return [slot.value, slot.set];
		},
		useRef(first: unknown): { current: unknown } {
			const at = cursor++;
			return (slots[at] ?? (slots[at] = { current: first })) as { current: unknown };
		},
		useMemo: memoHook,
		useCallback: (callback: unknown, deps?: readonly unknown[]) => memoHook(() => callback, deps),
		useEffect: effectHook,
		useLayoutEffect: effectHook,
		useContext: (context: { _currentValue: unknown }) => context._currentValue,
		useDebugValue: () => undefined,
		// A ref object handed to the component itself gets its handle (the node-config form's submit); a child's is never drawn
		useImperativeHandle: (ref: unknown, create: () => unknown) => {
			if (ref !== null && typeof ref === 'object' && 'current' in ref) (ref as { current: unknown }).current = create();
		},
		// The store's snapshot as it is now: the test draws again after the store changes
		useSyncExternalStore: (_subscribe: unknown, getSnapshot: () => unknown) => getSnapshot(),
	};

	let tree: React.ReactElement | null = null;
	return {
		render(next) {
			if (next) props = { ...props, ...next };
			// Again until no state changed: an effect's update is drawn before the test looks
			for (let pass = 0; pass < 25; pass++) {
				dirty = false;
				cursor = 0;
				const previous = DISPATCHER.current;
				DISPATCHER.current = dispatcher;
				try {
					tree = component(props);
				} finally {
					DISPATCHER.current = previous;
				}
				const effects = pending;
				pending = [];
				for (const effect of effects) effect();
				if (!dirty) return tree;
			}
			throw new Error('The component did not settle');
		},
	};
}

// =============================================================================
// FINDING ELEMENTS
// =============================================================================

/**
 * Every element of a tree that matches, through children and a panel's footer.
 *
 * @param node - The tree.
 * @param match - The test.
 * @returns The elements, in tree order.
 */
export function findAll(node: React.ReactNode, match: (element: React.ReactElement) => boolean): React.ReactElement[] {
	const found: React.ReactElement[] = [];
	React.Children.forEach(node, (child) => {
		if (!React.isValidElement(child)) return;
		if (match(child)) found.push(child);
		const props = child.props as { children?: React.ReactNode; footer?: React.ReactNode };
		found.push(...findAll(props.children, match), ...findAll(props.footer, match));
	});
	return found;
}

/**
 * The one element of a tree that matches, else undefined.
 *
 * @param node - The tree.
 * @param match - The test.
 * @returns The element.
 */
export function find(node: React.ReactNode, match: (element: React.ReactElement) => boolean): React.ReactElement | undefined {
	return findAll(node, match)[0];
}
