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
// EXPLORER — EXECUTE GATE (connections whose node refuses `execute`)
// =============================================================================
//
// Neither the database nor the graph base reports `allow_execute` up front:
// `execute` is always listed and refuses at call time. So the state is learned
// from the first refusal and kept per endpoint key, module-level, so every
// view of the connection sees it. Until it is cleared, the app's controls that
// send statements stay disabled with the reason the app passed when it learned.
// =============================================================================

import { useSyncExternalStore } from 'react';

/** Whether statements may be sent, and why not when they may not. */
export interface ExecuteGate {
	/** True once the node has refused `execute` on this connection. */
	off: boolean;
	/** The disabled reason for controls that send statements. */
	reason: string | undefined;
}

/** Disabled state for a Button that sends statements. */
export interface GatedControl {
	disabled: boolean;
	/** The gate's reason; the other causes have none to give. */
	disabledReason: string | undefined;
}

/**
 * The node's refusal to execute (db_instance_base.py, graph_instance_base.py,
 * db_hotdata), at the start only: the node raises it bare, so the same words
 * further in are the database quoting a name, not a refusal.
 */
const EXECUTE_REFUSAL = /^\s*(?:execute tool is disabled|db_hotdata: raw SQL execution is disabled)/i;

const OPEN: ExecuteGate = { off: false, reason: undefined };

const gates = new Map<string, ExecuteGate>();
const listeners = new Set<() => void>();

/**
 * Whether a failure is the node refusing `execute` (`allow_execute` is off).
 *
 * @param message - The error text as it reached the app.
 * @returns True for the node's refusal, false for anything else.
 */
export function isExecuteRefusal(message: string): boolean {
	return EXECUTE_REFUSAL.test(message ?? '');
}

/**
 * Subscribe to every change of the gate.
 *
 * @param cb - Called after any connection's state changes.
 * @returns The unsubscribe function.
 */
export function subscribeExecuteGate(cb: () => void): () => void {
	listeners.add(cb);
	return () => {
		listeners.delete(cb);
	};
}

/**
 * The gate for one connection.
 *
 * @param key - The endpoint key.
 * @returns A stable object, safe as a useSyncExternalStore snapshot.
 */
export function executeGate(key: string): ExecuteGate {
	return gates.get(key) ?? OPEN;
}

/**
 * Mark a connection as execute-off when a failure says so. A repeat refusal
 * keeps the first reason.
 *
 * @param key - The endpoint key.
 * @param message - The failed call's error text.
 * @param reason - The disabled reason to show; defaults to the message itself.
 * @returns True when the message was the node's `allow_execute` refusal.
 */
export function learnExecuteOff(key: string, message: string, reason: string = message.trim()): boolean {
	if (!isExecuteRefusal(message)) return false;
	if (!gates.has(key)) {
		gates.set(key, { off: true, reason });
		listeners.forEach((fn) => fn());
	}
	return true;
}

/**
 * Disable a control that sends statements while the gate is off.
 *
 * @param gate - The connection's gate.
 * @param otherwise - Whether the control is disabled for another cause.
 * @returns The Button's `disabled` and `disabledReason`.
 */
export function gatedControl(gate: ExecuteGate, otherwise: boolean): GatedControl {
	return { disabled: otherwise || gate.off, disabledReason: gate.reason };
}

/**
 * Let statements through again: the next refusal re-learns the state.
 *
 * @param key - The endpoint key.
 */
export function clearExecuteOff(key: string): void {
	if (gates.delete(key)) listeners.forEach((fn) => fn());
}

/**
 * Subscribe a view to one connection's gate.
 *
 * @param key - The endpoint key.
 * @returns The current gate.
 */
export function useExecuteGate(key: string): ExecuteGate {
	return useSyncExternalStore(subscribeExecuteGate, () => executeGate(key));
}
