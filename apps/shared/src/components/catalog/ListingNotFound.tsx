// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LISTING NOT FOUND: a listing address that opens nothing
// =============================================================================

import React, { useEffect, useRef } from 'react';
import type { ICatalogPalette } from './palette';
import { useCatalogStyles } from './catalogStyles';

interface ListingNotFoundProps {
	/** The colours the picker draws with (the face only). */
	t: ICatalogPalette;
	/** Goes to the Catalog. */
	onBack: () => void;
}

/**
 * What a listing address shows when the catalog holds no entry for it. The
 * same answer whether the entry does not exist or is not the viewer's to see.
 */
export function ListingNotFound({ t, onBack }: ListingNotFoundProps): React.ReactElement {
	useCatalogStyles();
	// The page's name takes the focus, as a listing's does
	const titleRef = useRef<HTMLHeadingElement | null>(null);
	useEffect(() => titleRef.current?.focus({ preventScroll: true }), []);
	return (
		<div className="rr-dk-ct" style={{ fontFamily: t.font }}>
			<div className="rr-dk-pp-gone">
				<h1 ref={titleRef} tabIndex={-1}>Not in the Catalog</h1>
				<p>Nothing you can open lives at this address. It may have been taken down, or the address may be wrong.</p>
				<button type="button" className="rr-dk-ct-btn" onClick={onBack}>
					Go to the Catalog
				</button>
			</div>
		</div>
	);
}
