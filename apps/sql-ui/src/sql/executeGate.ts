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
// SQL — EXECUTE GATE (connections whose node refuses `execute`)
// =============================================================================
//
// The node does not report `allow_execute` up front: `dialect` and
// `get_schema` do not carry it, and `execute` is always listed and refuses
// at call time. So the state is learned from the first refusal and kept per
// endpoint key, module-level like the schema store, so every view of the
// connection sees it. Until it is cleared (Try again on the warning, or
// Refresh Schema), Run, Run all, Explain and Apply stay disabled with
// ALLOW_EXECUTE_OFF_TEXT as the reason.
// =============================================================================

import { useSyncExternalStore } from 'react';
import type { SqlSession } from '../connect';
import { refreshSchema } from '../schema/schemaStore';
import { ALLOW_EXECUTE_OFF_TEXT, isExecuteRefusal } from './failure';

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

const OPEN: ExecuteGate = { off: false, reason: undefined };
const OFF: ExecuteGate = { off: true, reason: ALLOW_EXECUTE_OFF_TEXT };

const offKeys = new Set<string>();
const listeners = new Set<() => void>();

/**
 * Subscribe to every change of the gate.
 *
 * @param cb - Called after any connection's state changes.
 * @returns The unsubscribe function.
 */
export function subscribeExecuteGate(cb: () => void): () => void {
	listeners.add(cb);
	return () => { listeners.delete(cb); };
}

/**
 * The gate for one connection.
 *
 * @param key - The endpoint key.
 * @returns A stable object, safe as a useSyncExternalStore snapshot.
 */
export function executeGate(key: string): ExecuteGate {
	return offKeys.has(key) ? OFF : OPEN;
}

/**
 * Mark a connection as execute-off when a failure says so.
 *
 * @param key - The endpoint key.
 * @param message - The failed call's error text.
 * @returns True when the message was the node's `allow_execute` refusal.
 */
export function learnExecuteOff(key: string, message: string): boolean {
	// Same predicate as describeFailure, so the gate and the failure text agree.
	if (!isExecuteRefusal(message)) return false;
	if (!offKeys.has(key)) {
		offKeys.add(key);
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
	if (offKeys.delete(key)) listeners.forEach((fn) => fn());
}

/**
 * The Refresh Schema action: re-read the schema and forget a learned refusal,
 * since the user may have turned `allow_execute` on in the meantime.
 *
 * @param session - The connection's session.
 * @returns A promise that settles once the fresh read has landed.
 */
export function refreshSchemaAndRecheck(session: SqlSession): Promise<void> {
	clearExecuteOff(session.endpoint.key);
	return refreshSchema(session, { fresh: true });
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
