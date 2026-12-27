// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * PaneOverDialog — a dialog that opens the connection screen gives way to
 * it. A dialog is a modal over the whole page; the connection screen is a
 * panel contained in the surface below it, so a dialog left open sits over
 * the screen and takes its clicks. While a pane is open the dialog is not
 * drawn and the screen is; when the screen closes, saved or not, the owner
 * is told and the dialog is drawn again (the owner checks again what the
 * screen may have changed).
 *
 * "Connections required" (a refused Play, `playRefused.ts`) and the publish
 * check (`PublishConfirmDialog`) both draw through this.
 */

import type { ReactElement, ReactNode } from 'react';
import { ConnectionPane } from 'shell';
import type { ConnectionPaneRequest, IConnection } from 'shell';

/** Props for {@link PaneOverDialog}. */
export interface IPaneOverDialogProps {
	/** The connection screen open in the dialog's place, or null while the dialog shows. */
	pane: ConnectionPaneRequest | null;
	/** The dialog, drawn while no pane is open. */
	children: ReactNode;
	/** The screen closed, after a save or without one: the dialog comes back. */
	onPaneClosed(): void;
	/** The screen saved a connection. */
	onPaneSaved?(connection: IConnection, request: ConnectionPaneRequest): void;
}

/**
 * The dialog, or the connection screen in its place.
 *
 * @param props - See {@link IPaneOverDialogProps}.
 * @returns The one of them that shows.
 */
export function PaneOverDialog({ pane, children, onPaneClosed, onPaneSaved }: IPaneOverDialogProps): ReactElement {
	if (pane) return <ConnectionPane request={pane} onClose={onPaneClosed} {...(onPaneSaved ? { onSaved: onPaneSaved } : {})} />;
	return <>{children}</>;
}
