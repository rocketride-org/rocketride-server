// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The mascot as a still figure in a cover. AgentMascot is a whole svg of its own with every state and loop in it, so
 * he is put together here from its shapes, in its 24 units.
 */

import React, { useId } from 'react';
import { BLUSH_L, BLUSH_R, EYES, HAPPY_EYES_D, MOUTHS_D, RING_D, RING_FRONT_D, STAR_D, hatch } from 'shared/tools/agent/AgentMascot';
import { Shape } from './shapes';

export const RING_TILT = 'rotate(-12 12 12)';

/** The weight of his lines, in his units. */
export const INK = 0.85;

export interface MascotProps {
	/** Where the middle of the planet stands on the cover. */
	at: readonly [number, number];
	/** The size of one of his 24 units on the cover. */
	size: number;
	/** How far he leans, in degrees. */
	lean?: number;
	/** How far his eyes are turned from straight ahead, in his units. */
	look?: readonly [number, number];
	happy?: boolean;
	mouth?: keyof typeof MOUTHS_D | 'o';
	/** How far his mouth is moved aside, for what he holds before his face. */
	mouthShift?: number;
	star?: boolean;
	/** What his ring passes in front of: something held through it, in his units. */
	held?: React.ReactNode;
	/** What is in front of all of him: worn or held before his face, in his units. */
	worn?: React.ReactNode;
}

/** His place on the cover, for a layer in his own units. */
const placeOf = ({ at: [x, y], size, lean = 0 }: MascotProps): string => `translate(${x} ${y}) rotate(${lean}) scale(${size}) translate(-12 -12)`;

/** An id of its own for a url() reference, which useId's colons do not belong in. */
export const useUrlId = (): string => `rr-cover-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`;

const Planet: React.FC = () => (
	<>
		<g transform={RING_TILT}>
			<Shape d={RING_D} paint="air-line" line={INK + 1.4} />
		</g>
		<circle cx="12" cy="12" r={6 + INK / 2 + 0.75} className="rr-cover-air" />
		<circle cx="12" cy="12" r="6" className="rr-cover-ink-edged" strokeWidth={INK} />
	</>
);

const Ring: React.FC<Pick<MascotProps, 'held'>> = ({ held }) => {
	const planet = useUrlId();
	return (
		<>
			{/* the planet's own line gives way to the ring in front of it, and nothing outside the planet does */}
			<clipPath id={planet}>
				<circle cx="12" cy="12" r={6 + INK / 2 + 0.08} />
			</clipPath>
			<g clipPath={`url(#${planet})`}>
				<g transform={RING_TILT}>
					<Shape d={RING_FRONT_D} paint="paper-line" line={INK + 1.3} butt />
				</g>
			</g>
			{held}
			<g transform={RING_TILT}>
				<Shape d={RING_D} paint="ink-line" line={INK} />
			</g>
		</>
	);
};

const Face: React.FC<Pick<MascotProps, 'look' | 'happy' | 'mouth' | 'mouthShift'>> = ({ look: [dx, dy] = [0, 0], happy, mouth = 'smile', mouthShift = 0 }) => {
	const blush = useUrlId();
	return (
		<>
			<radialGradient id={blush} className="rr-cover-blush">
				<stop offset="0" stopOpacity=".85" />
				<stop offset=".55" stopOpacity=".55" />
				<stop offset="1" stopOpacity="0" />
			</radialGradient>
			{[BLUSH_L, BLUSH_R].map(({ x, y }) => (
				<g key={x} opacity=".8">
					<ellipse cx={x} cy={y} rx="1.05" ry=".55" fill={`url(#${blush})`} />
					<Shape d={hatch(x, y)} paint="ink-line" line={0.16} opacity={0.5} />
				</g>
			))}
			{happy ? <Shape d={HAPPY_EYES_D} paint="ink-line" line={INK} /> : [EYES.left, EYES.right].map((x) => <ellipse key={x} cx={x + dx} cy={EYES.y + dy} rx={EYES.rx} ry={EYES.ry} className="rr-cover-ink" />)}
			{mouth === 'o' ? (
				<ellipse cx="12" cy="13.1" rx=".6" ry=".7" className="rr-cover-ink" />
			) : (
				<g transform={mouthShift ? `translate(${mouthShift} 0)` : undefined}>
					<Shape d={MOUTHS_D[mouth]} paint="ink-line" line={INK} />
				</g>
			)}
		</>
	);
};

/** The whole mascot. */
export const MascotMark: React.FC<MascotProps> = (props) => (
	<g transform={placeOf(props)}>
		<Planet />
		<Ring held={props.held} />
		<Face {...props} />
		{props.worn}
		{props.star && <Shape d={STAR_D} paint="ink-solid" line={INK} />}
	</g>
);

/** The mascot behind something (the children), holding its edge with his ring. */
export const MascotBehind: React.FC<MascotProps & { children: React.ReactNode }> = ({ children, ...props }) => (
	<>
		<g transform={placeOf(props)}>
			<Planet />
			<Face {...props} />
		</g>
		{children}
		<g transform={placeOf(props)}>
			<Ring held={props.held} />
		</g>
	</>
);
