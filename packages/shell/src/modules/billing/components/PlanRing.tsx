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
 * PlanRing: the plan box's ring. The arc is the tokens left as a share of
 * the plan's allowance (a full arc when the server sends no allowance), the
 * number sits in its middle, and a small ink "!" marks a plan that needs
 * attention. Always drawn at 80px; the folded box scales it down (its
 * stylesheet, planBoxStyles.ts). Alerts are ink, never red, and nothing loops.
 */

import React from 'react';
import { formatCount } from '../../account/components/billingReads';
import { ringPercent, ringValueText } from '../planBox';
import type { PlanAlert } from '../planBox';
import { PB } from './planBoxStyles';

/** Props for {@link PlanRing}. */
export interface PlanRingProps {
	/** The org's token balance; below 0 when it owes tokens. */
	tokens: number;
	/** The tokens the plan gives each period, or null when the server sends none. */
	allowance: number | null;
	/** The plan's alert: draws the arc in ink (the box's class) and the "!". */
	alert: PlanAlert;
	/** True to pop the "!" in, the first time it shows. */
	pop?: boolean;
}

/**
 * The tokens left, as a ring in its slot.
 *
 * @param props - {@link PlanRingProps}.
 * @returns The ring.
 */
export function PlanRing({ tokens, allowance, alert, pop = false }: PlanRingProps): React.ReactElement {
	const pct = ringPercent(tokens, allowance);
	const left = Math.max(0, tokens);
	return (
		<div className={PB.slot}>
			<div
				className={PB.ring}
				role="meter"
				aria-label="Tokens left"
				aria-valuemin={0}
				aria-valuemax={allowance ?? Math.max(tokens, 1)}
				aria-valuenow={allowance ? Math.min(left, allowance) : left}
				aria-valuetext={ringValueText(tokens, allowance, alert)}
				data-left={left}
				data-pct={pct}
			>
				<svg viewBox="0 0 88 88" aria-hidden="true">
					<circle className={PB.track} cx={44} cy={44} r={40} pathLength={100} />
					<circle className={pct > 0 ? PB.arc : `${PB.arc} ${PB.empty}`} cx={44} cy={44} r={40} pathLength={100} strokeDashoffset={100 - pct} />
				</svg>
				<span className={PB.n} aria-hidden="true">
					{formatCount(left)}
				</span>
			</div>
			{alert && (
				<span className={pop ? `${PB.alert} ${PB.pop}` : PB.alert} aria-hidden="true">
					!
				</span>
			)}
		</div>
	);
}
