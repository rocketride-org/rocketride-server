// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LISTING NOT FOUND: a listing address that opens nothing
// =============================================================================

import React from 'react';
import { Button } from 'shell';
import type { ICatalogPalette } from './palette';

interface ListingNotFoundProps {
	/** The colours the picker draws with. */
	t: ICatalogPalette;
	/** Goes to the Catalog. */
	onBack: () => void;
}

/**
 * What a listing address shows when the catalog holds no entry for it. The
 * same answer whether the entry does not exist or is not the viewer's to see.
 */
export function ListingNotFound({ t, onBack }: ListingNotFoundProps): React.ReactElement {
	return (
		<div style={{ padding: '40px 0', textAlign: 'center' }}>
			<h1 style={{ margin: 0, fontSize: 20, fontWeight: 700, color: t.textPri }}>Not in the Catalog</h1>
			<p style={{ margin: '8px auto 16px', maxWidth: 480, fontSize: 14, color: t.textSec }}>
				Nothing you can open lives at this address. It may have been taken down, or the address may be wrong.
			</p>
			<Button variant="secondary" small onClick={onBack}>
				Go to the Catalog
			</Button>
		</div>
	);
}
