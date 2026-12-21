// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * acParts: the Settings-look pieces the Agent Connections pages share: a card
 * with a small uppercase caption, the lead line with an action at its right,
 * and a Settings button. Drawn with the Settings classes, so each host's
 * theme shows through.
 */

import type { ReactElement, ReactNode } from 'react';
import { injectSettingsStyles } from '../../components/settings/settingsStyles';

/** Props for {@link AcCard}. */
export interface IAcCardProps {
	/** The caption, as an element holding its words. */
	header?: ReactElement<{ children?: ReactNode }>;
	/** The rows. */
	children?: ReactNode;
}

/**
 * A card with a small uppercase caption.
 *
 * @param props - {@link IAcCardProps}.
 * @returns The card.
 */
export function AcCard({ header, children }: IAcCardProps): ReactElement {
	injectSettingsStyles();
	return (
		<section className="rr-set-card rr-set-accard">
			{header && <h4 className="rr-set-cap">{header}</h4>}
			{children}
		</section>
	);
}

/**
 * The page's lead line, with an action or a status at its right.
 *
 * @param props - The words and what sits at the right.
 * @returns The line.
 */
export function AcLead({ text, right }: { text: string; right?: ReactNode }): ReactElement {
	injectSettingsStyles();
	return (
		<div className="rr-set-actop">
			<p className="rr-set-lead">{text}</p>
			{right}
		</div>
	);
}

/** Props for {@link AcButton}. */
export interface IAcButtonProps {
	/** The words. */
	children: ReactNode;
	/** Ink (the page's main action) or the plain bordered button. */
	ink?: boolean;
	/** Click. */
	onClick?: () => void;
}

/**
 * A Settings button.
 *
 * @param props - {@link IAcButtonProps}.
 * @returns The button.
 */
export function AcButton({ children, ink, onClick }: IAcButtonProps): ReactElement {
	return (
		<button type="button" className={ink ? 'rr-set-btn is-ink' : 'rr-set-btn'} onClick={onClick}>
			{children}
		</button>
	);
}
