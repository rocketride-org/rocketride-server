// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * RefusedCredentialNotice — the one notice every connection panel shows when
 * the server refused the credential its connection presented.
 *
 * The wording comes from refusedCredential.ts (it differs by mode: a saved
 * sign-in, an API key, a key the extension manages). The actions, when a
 * panel has any for this state (the cloud panel's Sign In Again / Sign Out),
 * are its children.
 */

import React from 'react';
import { Banner } from 'shell';
import { refusedCredentialText } from './refusedCredential';
import type { IRefusedCredentialFacts } from './refusedCredential';

// =============================================================================
// TYPES
// =============================================================================

export interface IRefusedCredentialNoticeProps {
	/** What was refused, and in which mode. */
	facts: IRefusedCredentialFacts;
	/** The panel's actions for this state, drawn in a row under the notice. */
	children?: React.ReactNode;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The refused-credential notice.
 *
 * @param props - See {@link IRefusedCredentialNoticeProps}.
 * @returns The notice, with the panel's actions under it when given.
 */
export const RefusedCredentialNotice: React.FC<IRefusedCredentialNoticeProps> = ({ facts, children }) => (
	<div>
		<Banner variant="warning">{refusedCredentialText(facts)}</Banner>
		{children ? <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>{children}</div> : null}
	</div>
);
