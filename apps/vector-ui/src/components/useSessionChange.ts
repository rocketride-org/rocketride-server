// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Notices when the session becomes another one, so that what was started in the last one is not taken for the next one's. */

import { useRef } from 'react';
import { ConnectionManager, useShellEvent } from 'shell';
import type { AuthUser } from 'shell';

/** Whose session it is: an address can lead elsewhere for another person or organization. */
const identityOf = (user: AuthUser | undefined): string => (user ? `${user.userId} ${user.organization?.id ?? ''}` : '');

/**
 * Calls back when the person signs out, and when the session becomes another
 * person's or organization's. The shell keeps one client through all of these,
 * so comparing the client tells none of them.
 *
 * @param onChange - Called at each change.
 */
export function useSessionChange(onChange: () => void): void {
	const who = useRef<string | null>(null);
	who.current ??= identityOf(ConnectionManager.getInstance().getAccountInfo());
	const nowIs = (user: AuthUser | undefined): void => {
		const last = who.current;
		who.current = identityOf(user);
		// Before the shell first said who it is, there was nobody else.
		if (last && last !== who.current) onChange();
	};
	useShellEvent('shell:login', ({ user }) => nowIs(user));
	useShellEvent('shell:accountUpdate', (user) => nowIs(user));
	useShellEvent('shell:logout', () => nowIs(undefined));
}
