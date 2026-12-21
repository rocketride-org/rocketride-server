// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useDesktopLayout: the person's groups on screen, and how to change them
// =============================================================================
//
// Thin: the rules are in desktopEdit.ts. This keeps the edit state, sends
// each change through one saver (client.account.setDesktop) and shows the
// toasts the rules ask for.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { showToast } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { EDIT_START, applyEdit, reconcile, settle, shownLayout, type EditOp, type EditState } from './desktopEdit';
import type { EditResult, LayoutDoc } from './groups';
import { createLayoutSaver, type SendLayout } from './layoutSaver';

/**
 * Writes one layout through the signed-in client.
 *
 * @param layout - The layout's version and groups.
 * @param rev - The rev it was built from.
 * @returns The new rev.
 */
const sendLayout: SendLayout = (layout, rev) => {
	const client = ConnectionManager.getInstance().getClient();
	if (!client) return Promise.reject(new Error('Not connected'));
	return client.account.setDesktop(layout, rev);
};

/**
 * The person's groups on screen and the way to change them.
 *
 * @param server - The server's layout (from the sign-in reply), or null for none.
 * @returns The layout to draw (null for none) and `apply`, which runs one edit and saves it at once.
 */
export function useDesktopLayout(server: LayoutDoc | null): {
	doc: LayoutDoc | null;
	apply(op: EditOp): EditResult | undefined;
} {
	const [state, setState] = useState<EditState>(EDIT_START);
	// The latest state and server layout, so two quick edits chain and the saver's answer reads the current ones
	const stateRef = useRef(state);
	const serverRef = useRef(server);
	useEffect(() => {
		serverRef.current = server;
	});

	const commit = useCallback((next: EditState) => {
		if (next === stateRef.current) return;
		stateRef.current = next;
		setState(next);
	}, []);

	const saver = useMemo(
		() =>
			createLayoutSaver(sendLayout, (outcome, rev) => {
				const step = settle(stateRef.current, outcome, serverRef.current, rev);
				commit(step.state);
				if (step.toast) showToast(step.toast);
			}),
		[commit],
	);

	// The server's layout changed (a save's push, another device): drop the own copy once it has caught up
	useEffect(() => {
		commit(reconcile(stateRef.current, server));
	}, [server, commit]);

	const apply = useCallback(
		(op: EditOp): EditResult | undefined => {
			const step = applyEdit(stateRef.current, serverRef.current, op);
			commit(step.state);
			if (step.send) saver.save(step.send.layout, step.send.rev);
			if (step.toast) showToast(step.toast);
			return step.result;
		},
		[commit, saver],
	);

	return { doc: shownLayout(state, server), apply };
}
