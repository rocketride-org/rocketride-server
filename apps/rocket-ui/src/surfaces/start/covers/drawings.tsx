// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The covers: for each kind of app a small screen of one, 240 by 150, with the mascot as somebody in it: the player,
 * the one who answers, the pin on the map. Which kind an app is, AppCover decides.
 */

import React from 'react';
import type { COVERS, CoverKind } from 'shared/modules/agent/covers';
import { INK, MascotBehind, MascotMark, RING_TILT, useUrlId } from './MascotMark';
import { Box, Dot, Shape, Tick, Words, type Stand } from './shapes';

// =============================================================================
// WHAT HE HOLDS AND WEARS, IN HIS OWN UNITS
// =============================================================================

/** Puts the mascot, or what he holds, on something other than the cover's ground. */
const On: React.FC<{ stand: Stand; children: React.ReactNode }> = ({ stand, children }) => <g className={`rr-cover-${stand}`}>{children}</g>;

type Point = readonly [number, number];

/** A tool with its tip at one point, held through another. It is drawn upright, its tip at 0 0. */
const Tool: React.FC<{ tip: Point; through: Point; children: React.ReactNode }> = ({ tip: [x, y], through: [gx, gy], children }) => (
	<g transform={`translate(${x} ${y}) rotate(${((Math.atan2(x - gx, gy - y) * 180) / Math.PI).toFixed(1)})`}>{children}</g>
);

const BRUSH = 'M0 0C1.4 1.1 1.5 2.6 .8 4H-.8C-1.5 2.6 -1.4 1.1 0 0ZM-.8 4H.8C1.1 5.4 1.1 6.4 .9 7.6L.45 13.4Q0 14 -.45 13.4L-.9 7.6C-1.1 6.4 -1.1 5.4 -.8 4Z';
const Brush: React.FC = () => (
	<>
		<Shape d={BRUSH} paint="air-line" line={1.9} />
		<Shape d={BRUSH} paint="ink-soft" line={0.6} />
		<Shape d="M0 0C1.1 .9 1.4 1.7 1.2 2.6Q0 1.9 -1.2 2.6C-1.4 1.7 -1.1 .9 0 0Z" paint="accent" />
	</>
);

const PENCIL = 'M0 0L1.2 2.8V12.5H-1.2V2.8Z';
const Pencil: React.FC = () => (
	<>
		<Shape d={PENCIL} paint="air-line" line={2} />
		<Shape d={PENCIL} paint="ink-soft" line={0.7} />
		<Shape d="M0 0L.6 1.4H-.6ZM-1.2 10.6H1.2V12.5H-1.2Z" paint="ink-solid" line={0.4} />
	</>
);

const Marker: React.FC = () => (
	<>
		<Shape d="M-1.5 2V11.5H1.5V2L.8 0H-.8Z" paint="air-line" line={2} />
		<Shape d="M-1.5 2.4V11.5H1.5V2.4Z" paint="ink-soft" line={0.7} />
		<Shape d="M-1 2.4V.4L1 -.4V2.4Z" paint="ink-solid" line={0.5} />
	</>
);

/** A rubber stamp at the end of his ring, which holds it by the neck. */
const STAMP = 'M23.4 4.2C25.2 4.2 26.2 5.2 26.2 6.4C26.2 7.7 24.7 8 24.7 9.2V12.6H26.9Q27.7 12.6 27.7 13.4V17H19.1V13.4Q19.1 12.6 19.9 12.6H22.1V9.2C22.1 8 20.6 7.7 20.6 6.4C20.6 5.2 21.6 4.2 23.4 4.2Z';
const Stamp: React.FC = () => (
	<On stand="on-paper">
		<Shape d={STAMP} paint="air-line" line={2.6} />
		<Shape d={STAMP} paint="ink-soft" line={0.8} />
		<Shape d="M19.1 15.7H27.7V17H19.1Z" paint="ink-solid" line={0.8} />
	</On>
);

const Lens: React.FC = () => (
	<>
		<Shape d="M17.2 13L21.6 18" paint="air-line" line={3.6} />
		<Shape d="M17.2 13L21.6 18" paint="ink-line" line={1.9} />
		<Dot at={[14.9, 10.5]} r={3.3} paint="ink-edged" line={0.95} />
		<ellipse cx="14.6" cy="10.6" rx="1.35" ry="1.75" className="rr-cover-ink" />
		<Dot at={[15.1, 9.9]} r={0.5} paint="paper" />
	</>
);

/** KindMascot's headphones and director's cap. */
const HEADBAND = 'M5.2 8C4.6 1.7 19.4 1.7 18.8 8';
const Headphones: React.FC = () => (
	<g transform={RING_TILT}>
		<Shape d={HEADBAND} paint="air-line" line={2} />
		<Shape d={HEADBAND} paint="ink-line" line={INK} />
		<Shape d="M6.9 7.3V11.9Q6.9 12.5 6.3 12.5C4.7 12.3 4 11.2 4 9.6S4.7 6.8 6.3 6.7Q6.9 6.7 6.9 7.3ZM17.1 7.3V11.9Q17.1 12.5 17.7 12.5C19.3 12.3 20 11.2 20 9.6S19.3 6.8 17.7 6.7Q17.1 6.7 17.1 7.3Z" paint="ink-solid" line={0.5} />
	</g>
);
const Cap: React.FC = () => <Shape d="M7.4 8.3C6.2 8.4 4.6 8.9 3.3 9.1C2.6 9.2 2.4 8.4 3 8C4.2 7.2 5.6 6.7 6.7 6.5C7 3.9 9.2 2.3 11.8 2.3C14.8 2.3 17 4.2 17.1 7.2Q17.1 7.9 16.4 7.7Q12 6.5 7.4 8.3Z" paint="ink-soft" line={INK} />;

// =============================================================================
// THE COVERS
// =============================================================================

const heart = (x: number): string => `M${x} 24C${x - 9} 18 ${x - 6} 11 ${x} 15.5C${x + 6} 11 ${x + 9} 18 ${x} 24Z`;

/** The player, mid-jump over the gap. */
const Hop: React.FC = () => (
	<>
		<Shape d={heart(20) + heart(38)} paint="accent" />
		<Shape d={heart(56)} paint="tint" />
		{[-6, 18, 42, 66, 162, 186, 210, 234].map((x) => (
			<React.Fragment key={x}>
				<Box at={[x + 1, 117, 22, 22]} r={3} paint="accent" />
				<Box at={[x + 1, 141, 22, 22]} r={3} paint="tint" />
			</React.Fragment>
		))}
		<Box at={[19, 69, 22, 22]} r={3} paint="tint" />
		<Box at={[43, 69, 22, 22]} r={3} paint="tint" />
		<Shape d="M72 106Q80 78 96 64" paint="accent-line" line={3} dash="1 8" />
		<Dot at={[168, 78]} r={6.5} paint="accent-edged" line={2.6} />
		<Dot at={[182, 97]} r={6.5} paint="accent-edged" line={2.6} />
		<Shape d="M214 116V46" paint="accent-line" line={3.4} />
		<Shape d="M214 46L190 55L214 65Z" paint="accent" />
		<MascotMark at={[122, 58]} size={3.9} lean={-8} happy mouth="grin" />
	</>
);

/** The other squares of the board. */
const BOARD = Array.from({ length: 60 }, (_, i) => [i % 10, Math.floor(i / 10)] as const).filter(([col, row]) => (row + col) % 2);

/** The head of the snake, about to eat. */
const Snake: React.FC = () => (
	<>
		{BOARD.map(([col, row]) => (
			<Box key={`${col} ${row}`} at={[col * 25 - 5, row * 25, 25, 25]} paint="tint" opacity={0.3} />
		))}
		<Shape d="M20 125H82.5V62H128" paint="accent-line" line={21} />
		<Shape d="M36 125H82.5V62H128" paint="ground-line" line={2.4} dash="0 14" />
		<Shape d="M207 54C199 48 190 54 192 64C194 74 201 78 207 75C213 78 220 74 222 64C224 54 215 48 207 54Z" paint="accent" />
		<Shape d="M207 53Q207 46 212 42" paint="ink-line" line={2.6} />
		<MascotMark at={[143, 62]} size={4} mouth="o" look={[0.7, 0]} />
	</>
);

/** The one who answers. */
const Answer: React.FC = () => (
	<>
		<Box at={[120, 14, 104, 30]} r={13} paint="accent" />
		<Words lines={[[134, 23, 74], [134, 31, 48]]} paint="on" />
		<Shape d="M98 56H202Q214 56 214 68V94Q214 106 202 106H98Q90 106 88 98L76 92L86 84V68Q86 56 98 56Z" paint="accent-edged" line={2.4} />
		<Words lines={[[100, 68, 98], [100, 79, 82], [100, 90, 54]]} paint="tint" size={5} />
		<Box at={[16, 120, 208, 20]} r={10} paint="accent-edged" line={2} />
		<Words lines={[[28, 128, 58]]} paint="tint" />
		<Dot at={[213, 130]} r={7} paint="accent" />
		<Shape d="M213 133.5V126.5M210 129.3L213 126.3L216 129.3" paint="on-line" line={1.6} />
		<MascotMark at={[42, 78]} size={3.7} mouth="grin" look={[0.4, -0.1]} />
	</>
);

/** Thinking of a reply, on top of his own bubble. */
const Typing: React.FC = () => (
	<>
		<Box at={[132, 14, 128, 28]} r={13} paint="accent" />
		<Words lines={[[146, 23, 70], [146, 30, 46]]} paint="on" />
		<MascotBehind at={[84, 58]} size={4} look={[0.6, -0.4]} mouth="small">
			<Shape d="M34 68H142Q156 68 156 82V104Q156 118 142 118H46L28 132V82Q28 68 34 68Z" paint="accent-edged" line={2.4} />
			<Dot at={[74, 97]} r={6} paint="tint" />
			<Dot at={[94, 97]} r={6} paint="tint" />
			<Dot at={[114, 97]} r={6} paint="accent" />
		</MascotBehind>
		<Box at={[172, 126, 88, 40]} r={13} paint="tint" />
	</>
);

/** Over the edge of the page, marking the line that matters. */
const Mark: React.FC = () => (
	<>
		<g transform="rotate(7 130 110)">
			<Box at={[82, 60, 112, 120]} r={6} paint="tint" />
		</g>
		<MascotBehind
			at={[122, 42]}
			size={4.4}
			look={[0.5, 0.5]}
			held={
				<Tool tip={[27.4, 24.8]} through={[21.4, 10]}>
					<Marker />
				</Tool>
			}
		>
			<Box at={[66, 53, 116, 120]} r={6} paint="accent-edged" line={2.4} />
			<Words lines={[[80, 74, 60], [80, 84, 74], [80, 118, 84], [80, 129, 66], [80, 140, 78]]} paint="tint" size={5} />
			<Box at={[76, 95, 94, 14]} r={3} paint="accent" />
			<Words lines={[[82, 100, 72]]} paint="on" />
		</MascotBehind>
	</>
);

/** A bill, checked, and the stamp just lifted from it. */
const StampedBill: React.FC = () => (
	<>
		<Box at={[66, 12, 152, 160]} r={6} paint="accent-edged" line={2.4} />
		<Box at={[134, 25, 46, 9]} r={4.5} paint="accent" />
		<Dot at={[200, 30]} r={7} paint="tint" />
		<Words lines={[[134, 52, 40], [134, 67, 30], [134, 82, 36], [190, 52, 16], [190, 67, 16], [190, 82, 16]]} paint="tint" size={5} />
		<Shape d="M134 98H206" paint="accent-line" line={2.2} />
		<Box at={[164, 107, 42, 11]} r={3} paint="accent" />
		<g transform="rotate(-10 98 106)">
			<Dot at={[98, 106]} r={16} paint="accent-edged" line={3} />
			<Tick at={[91.5, 107]} paint="accent-line" line={3.6} />
		</g>
		<MascotMark at={[52, 50]} size={4} lean={4} mouth="grin" look={[0.7, 0.5]} held={<Stamp />} />
	</>
);

/** On the tallest bar. */
const Bars: React.FC = () => (
	<>
		{([[22, 34], [52, 50], [82, 42], [112, 62], [182, 56]] as const).map(([x, height]) => (
			<Box key={x} at={[x, 132 - height, 22, height + 3]} r={3} paint="tint" />
		))}
		<Box at={[142, 72, 32, 63]} r={3} paint="accent" />
		<Shape d="M12 134H228" paint="accent-line" line={2.6} />
		<Dot at={[40, 40]} r={15} paint="tint-line" line={9} />
		<Shape d="M40 25A15 15 0 0 1 53 47.5" paint="accent-line" line={9} butt />
		<Words lines={[[66, 32, 34]]} paint="accent" size={6} />
		<Words lines={[[66, 44, 24]]} paint="tint" size={5} />
		<MascotMark at={[158, 46]} size={4} happy mouth="grin" />
	</>
);

/** Riding the line up. */
const Line: React.FC = () => (
	<>
		<Shape d="M16 66H224M16 98H224" paint="tint-line" line={1.4} />
		<Shape d="M16 118L56 98L92 108L132 82L176 50V134H16Z" paint="tint" opacity={0.75} />
		<Shape d="M16 118L56 98L92 108L132 82L176 50" paint="accent-line" line={4} />
		<Shape d="M12 134H228" paint="accent-line" line={2.6} />
		{([[56, 98], [92, 108], [132, 82]] as const).map((at) => (
			<Dot key={at[0]} at={at} r={5} paint="accent-edged" line={2.6} />
		))}
		<Words lines={[[18, 18, 46]]} paint="accent" size={8} />
		<Words lines={[[18, 32, 28]]} paint="tint" size={5} />
		<MascotMark at={[180, 44]} size={3.9} lean={-14} mouth="grin" look={[0.4, -0.4]} />
	</>
);

/** Carrying a letter along the wire from step to step. */
const Pipeline: React.FC = () => (
	<>
		<Shape d="M58 38H70Q84 38 84 52V62Q84 76 98 76H182M58 114H70Q84 114 84 100V90Q84 76 98 76" paint="accent-line" line={3.4} />
		<Box at={[14, 18, 46, 40]} r={9} paint="accent-edged" line={2.6} />
		<Shape d="M26 28.5H48V47.5H26ZM26 30L37 39L48 30" paint="accent-line" line={2.4} />
		<Box at={[14, 94, 46, 40]} r={9} paint="accent-edged" line={2.6} />
		<Words lines={[[26, 105, 22], [26, 112, 22], [26, 119, 14]]} paint="accent" size={3.4} />
		<Box at={[182, 54, 46, 44]} r={9} paint="accent" />
		<Tick at={[196, 77]} paint="on-line" line={4} />
		<MascotBehind at={[130, 66]} size={4} lean={5} look={[0.7, 0]} mouth="grin">
			<g transform="rotate(5 130 92)">
				<Box at={[109, 76, 42, 30]} r={4} paint="air-line" line={7} />
				<Box at={[109, 76, 42, 30]} r={4} paint="ink-edged" line={3.2} />
				<Shape d="M110 79L130 94L150 79" paint="ink-line" line={3} />
			</g>
		</MascotBehind>
	</>
);

/** What comes back from the call, in a terminal that is dark in every theme, as the shelf's own is. */
const Endpoint: React.FC = () => (
	<g className="rr-cover-terminal">
		<Box at={[14, 14, 212, 150]} r={9} paint="paper" />
		<Box at={[14, 14, 212, 150]} r={9} paint="tint-line" line={2} />
		{[27, 37, 47].map((x) => (
			<Dot key={x} at={[x, 26]} r={3} paint="tint" />
		))}
		<Shape d="M27 40L33 45.5L27 51" paint="accent-line" line={3} />
		<Box at={[41, 42.5, 34, 7]} r={3.5} paint="accent" />
		<Words lines={[[81, 43.5, 76]]} paint="tint" size={5} />
		<Box at={[162, 40, 6, 12]} r={1} paint="ink" />
		<Shape d="M76 66C64 66 68 78 68 88C68 96 64 100 58 101C64 102 68 106 68 114C68 124 64 136 76 136M164 66C176 66 172 78 172 88C172 96 176 100 182 101C176 102 172 106 172 114C172 124 176 136 164 136" paint="accent-line" line={5} />
		<MascotMark at={[120, 101]} size={4} mouth="grin" star />
	</g>
);

/** Painting the picture that was asked for. */
const Paint: React.FC = () => {
	const canvas = useUrlId();
	return (
		<>
			<Box at={[14, 20, 20, 92]} r={8} paint="accent-edged" line={2} />
			<Dot at={[24, 34]} r={5} paint="accent" />
			<Dot at={[24, 50]} r={5} paint="tint" />
			<Dot at={[24, 66]} r={5} paint="ink" />
			<Dot at={[24, 82]} r={5} paint="accent-edged" line={2} />
			<Dot at={[24, 98]} r={5} paint="tint" />
			<clipPath id={canvas}>
				<rect x="46" y="16" width="136" height="104" rx="5" />
			</clipPath>
			<g clipPath={`url(#${canvas})`}>
				<Box at={[46, 16, 136, 104]} paint="paper" />
				<Dot at={[78, 44]} r={13} paint="accent" />
				<Shape d="M40 124V94L78 68L108 92L136 64L190 110V124Z" paint="tint" />
				<Shape d="M40 124V106Q80 92 112 108T190 104V124Z" paint="accent" />
			</g>
			<Box at={[46, 16, 136, 104]} r={5} paint="accent-line" line={2.6} />
			<MascotMark
				at={[188, 92]}
				size={4}
				look={[-0.7, -0.3]}
				held={
					<Tool tip={[-4.6, 3]} through={[2.7, 14]}>
						<Brush />
					</Tool>
				}
			/>
		</>
	);
};

/** Four tries, and he is in the one that is picked. */
const Pick: React.FC = () => (
	<>
		{([[12, 12], [12, 80], [170, 12], [170, 80]] as const).map(([x, y]) => (
			<Box key={`${x} ${y}`} at={[x, y, 58, 58]} r={6} paint="paper" />
		))}
		<Dot at={[30, 32]} r={8} paint="tint" />
		<Shape d="M13 60L34 44L50 56L69 48V64Q69 69 64 69H18Q13 69 13 64Z" paint="tint" />
		{[0, 72, 144, 216, 288].map((turn) => (
			<ellipse key={turn} cx="41" cy="97" rx="7" ry="10" className="rr-cover-tint" transform={`rotate(${turn} 41 109)`} />
		))}
		<Dot at={[41, 109]} r={6} paint="accent" />
		<Shape d="M206 22A19 19 0 1 0 218 52A17 17 0 0 1 206 22Z" paint="tint" />
		<Shape d="M171 118Q185 104 199 118T227 118V132Q227 137 222 137H176Q171 137 171 132Z" paint="tint" />
		<Shape d="M199 88V108H185Z" paint="accent" />
		{([[12, 12], [12, 80], [170, 12], [170, 80]] as const).map(([x, y]) => (
			<Box key={`${x} ${y}`} at={[x, y, 58, 58]} r={6} paint="tint-line" line={2.2} />
		))}
		<Box at={[80, 34, 80, 82]} r={8} paint="accent-edged" line={4.5} />
		<Shape d="M83 104Q102 92 120 102T157 98V108Q157 113 152 113H88Q83 113 83 108Z" paint="tint" />
		<On stand="on-paper">
			<MascotMark at={[120, 70]} size={3.4} happy star />
		</On>
		<Dot at={[158, 114]} r={11} paint="accent" />
		<Tick at={[152.5, 114.5]} paint="on-line" line={3} />
	</>
);

/** In the middle of the sound. */
const Sound: React.FC = () => (
	<>
		{[14, 30, 52, 36, 62, 24].map((height, i) => (
			<React.Fragment key={i}>
				<Box at={[12 + i * 11, 60 - height / 2, 6, height]} r={3} paint="accent" />
				<Box at={[222 - i * 11, 60 - height / 2, 6, height]} r={3} paint="tint" />
			</React.Fragment>
		))}
		<Dot at={[28, 126]} r={12} paint="accent" />
		<Shape d="M24.5 120.5V131.5L33.5 126Z" paint="on" />
		<Box at={[50, 123.5, 174, 5]} r={2.5} paint="tint" />
		<Box at={[50, 123.5, 70, 5]} r={2.5} paint="accent" />
		<Dot at={[120, 126]} r={6.5} paint="accent" />
		<MascotMark at={[120, 62]} size={4.1} happy mouth="grin" worn={<Headphones />} />
	</>
);

/** Speaking into the microphone. */
const Voice: React.FC = () => (
	<>
		{[22, 44, 70, 50, 82, 56, 30].map((height, i) => (
			<Box key={i} at={[160 + i * 11, 74 - height / 2, 6, height]} r={3} paint={i < 4 ? 'accent' : 'tint'} />
		))}
		<Shape d="M132 96V132M114 133H150M114 74V78A18 18 0 0 0 150 78V74" paint="ink-line" line={3.4} />
		<Box at={[121, 42, 22, 44]} r={11} paint="ink-edged" line={3.4} />
		<Shape d="M127 55H137M127 63H137M127 71H137" paint="accent-line" line={3} />
		<MascotMark at={[60, 72]} size={4.2} mouth="o" look={[0.6, 0.1]} />
	</>
);

/** On film, one frame after the other. */
const Video: React.FC = () => (
	<>
		<Box at={[-4, 8, 248, 106]} paint="accent" />
		{Array.from({ length: 13 }, (_, i) => (
			<React.Fragment key={i}>
				<Box at={[5 + i * 19, 14, 9, 7]} r={2} paint="ground" />
				<Box at={[5 + i * 19, 101, 9, 7]} r={2} paint="ground" />
			</React.Fragment>
		))}
		<Box at={[-30, 27, 88, 68]} r={4} paint="paper" />
		<Box at={[64, 27, 112, 68]} r={4} paint="paper" />
		<Box at={[182, 27, 88, 68]} r={4} paint="paper" />
		<On stand="on-paper">
			<g opacity=".45">
				<MascotMark at={[20, 76]} size={3.2} lean={10} worn={<Cap />} />
				<MascotMark at={[222, 72]} size={3.2} lean={-12} worn={<Cap />} />
			</g>
			<MascotMark at={[121, 63]} size={4} mouth="grin" look={[0.5, 0]} worn={<Cap />} />
		</On>
		<Box at={[12, 125, 78, 14]} r={4} paint="tint" />
		<Box at={[94, 125, 58, 14]} r={4} paint="accent" />
		<Box at={[156, 125, 72, 14]} r={4} paint="tint" />
		<Shape d="M121 119V145" paint="ink-line" line={3} />
	</>
);

/** Filling in the next field. */
const Form: React.FC = () => (
	<>
		<Box at={[14, 12, 142, 150]} r={8} paint="accent-edged" line={2.4} />
		<Words lines={[[27, 25, 34], [27, 64, 46]]} paint="accent" size={5} />
		<Box at={[27, 35, 116, 19]} r={5} paint="faint" />
		<Words lines={[[35, 42.5, 62]]} paint="tint" />
		<Box at={[27, 74, 116, 25]} r={5} paint="accent-edged" line={3} />
		<Shape d="M37 91q4 -13 8 -2t8 -2t8 0t8 -1t8 1t8 -2" paint="ink-line" line={2.6} />
		<Box at={[27, 110, 16, 16]} r={4} paint="accent" />
		<Tick at={[30.3, 118]} paint="on-line" line={2.4} />
		<Words lines={[[51, 116, 44]]} paint="tint" size={5} />
		<Box at={[27, 134, 44, 30]} r={5} paint="accent" />
		<MascotMark
			at={[190, 84]}
			size={4}
			look={[-0.7, 0.2]}
			held={
				<Tool tip={[-10.5, 13.6]} through={[2.4, 14]}>
					<Pencil />
				</Tool>
			}
		/>
	</>
);

/** Looking closely at what he found. */
const Search: React.FC = () => (
	<>
		<Box at={[16, 14, 208, 26]} r={13} paint="accent-edged" line={2.6} />
		<Dot at={[32, 26]} r={5} paint="accent-line" line={2.6} />
		<Shape d="M36 30L39.5 33.5" paint="accent-line" line={2.6} />
		<Words lines={[[48, 24, 66]]} paint="accent" size={5} />
		<Box at={[118, 19.5, 2.6, 14]} r={1} paint="ink" />
		{[52, 86, 120].map((y) => {
			const found = y === 86;
			return (
				<React.Fragment key={y}>
					<Box at={[16, y, 208, 28]} r={6} paint={found ? 'accent-edged' : 'paper'} line={found ? 2.6 : undefined} />
					<Box at={[23, y + 6, 16, 16]} r={4} paint={found ? 'accent' : 'tint'} />
					<Words lines={[[47, y + 7, 52]]} paint={found ? 'accent' : 'tint'} size={5} />
					<Words lines={[[47, y + 17, 74]]} paint="tint" />
				</React.Fragment>
			);
		})}
		<On stand="on-paper">
			<MascotMark at={[172, 94]} size={4.4} mouth="small" mouthShift={-1.2} worn={<Lens />} />
		</On>
	</>
);

/** At home in any page. */
const Page: React.FC = () => (
	<>
		<Box at={[18, 14, 204, 160]} r={9} paint="accent-edged" line={2.4} />
		<Shape d="M18 36V23Q18 14 27 14H213Q222 14 222 23V36Z" paint="accent" />
		{[30, 40, 50].map((x) => (
			<Dot key={x} at={[x, 25]} r={3} paint="on" />
		))}
		<Box at={[64, 21, 92, 8]} r={4} paint="on" opacity={0.45} />
		<Box at={[30, 48, 34, 9]} r={4.5} paint="accent" />
		<Words lines={[[30, 66, 34], [30, 78, 26], [30, 90, 30], [30, 102, 22], [76, 124, 62], [76, 136, 44]]} paint="tint" size={5} />
		<Box at={[76, 44, 134, 70]} r={6} paint="faint" />
		<Box at={[166, 123, 44, 17]} r={5} paint="accent" />
		<On stand="on-faint">
			<MascotMark at={[143, 84]} size={4} mouth="grin" star />
		</On>
	</>
);

/** One app among the others, and his is the one that is lit. */
const Grid: React.FC = () => (
	<>
		{([[18, 16], [18, 82], [180, 16], [180, 82]] as const).map(([x, y]) => (
			<React.Fragment key={`${x} ${y}`}>
				<Box at={[x, y, 42, 42]} r={11} paint="paper" />
				<Words lines={[[x + 8, y + 48, 26]]} paint="tint" />
			</React.Fragment>
		))}
		<Dot at={[39, 37]} r={10} paint="tint" />
		<Box at={[29, 93, 20, 20]} r={5} paint="tint" />
		<Shape d="M201 27L212 46H190Z" paint="tint" />
		<Shape d="M201 93V113M191 103H211" paint="tint-line" line={6} />
		<Box at={[73, 16, 94, 94]} r={23} paint="accent" />
		<Words lines={[[94, 120, 52]]} paint="accent" size={6} />
		<On stand="on-accent">
			<MascotMark at={[120, 63]} size={4} happy mouth="grin" />
		</On>
	</>
);

/** The days with something on, by their place among the eighteen shown. */
const BUSY_DAYS = [1, 8, 12, 17];

/** Today. */
const Calendar: React.FC = () => (
	<>
		<Box at={[24, 18, 192, 160]} r={9} paint="accent-edged" line={2.4} />
		<Shape d="M24 40V27Q24 18 33 18H207Q216 18 216 27V40Z" paint="accent" />
		<Shape d="M64 10V26M176 10V26" paint="ink-line" line={4.4} />
		{Array.from({ length: 18 }, (_, day) => {
			const x = 34 + (day % 6) * 29.5;
			const y = 48 + Math.floor(day / 6) * 31;
			// he stands on these two
			if (day === 9 || day === 10) return null;
			return (
				<React.Fragment key={day}>
					<Box at={[x, y, 25, 26]} r={4} paint="faint" />
					{BUSY_DAYS.includes(day) && <Box at={[x + 5, y + 16, 15, 5]} r={2.5} paint="accent" />}
				</React.Fragment>
			);
		})}
		<Dot at={[136, 92]} r={34} paint="accent" />
		<On stand="on-accent">
			<MascotMark at={[136, 92]} size={4} mouth="grin" />
		</On>
	</>
);

/** You are here. */
const Pin: React.FC = () => (
	<>
		<Shape d="M-6 104Q40 84 66 112T130 156" paint="tint-line" line={22} />
		<Shape d="M150 -6H250V44L182 54Z" paint="tint" opacity={0.75} />
		<Shape d="M-6 48L246 84M58 -6L44 156M196 -6L178 156M-6 134H250" paint="paper-line" line={9} />
		<Shape d="M20 134H96Q122 134 127 128" paint="accent-line" line={4} dash="1 9" />
		<Dot at={[20, 134]} r={7} paint="accent-edged" line={4} />
		<ellipse cx="128" cy="130" rx="13" ry="4" className="rr-cover-ink" opacity=".22" />
		<Shape d="M128 129C112 106 92 88 92 58A36 36 0 0 1 164 58C164 88 144 106 128 129Z" paint="accent" />
		<On stand="on-accent">
			<MascotMark at={[128, 57]} size={4} happy />
		</On>
	</>
);

/** Moving a card along. */
const Tasks: React.FC = () => (
	<>
		{[12, 87, 162].map((x) => (
			<React.Fragment key={x}>
				<Box at={[x, 12, 66, 160]} r={8} paint="paper" />
				<Box at={[x + 9, 21, 28, 6]} r={3} paint="accent" />
			</React.Fragment>
		))}
		{([[12, 36], [12, 68], [12, 100], [87, 116], [162, 36], [162, 116]] as const).map(([x, y]) => (
			<React.Fragment key={`${x} ${y}`}>
				<Box at={[x + 7, y, 52, 26]} r={5} paint="faint" />
				<Words lines={[[x + 14, y + 8, 34], [x + 14, y + 16, 22]]} paint="tint" />
			</React.Fragment>
		))}
		<Box at={[169, 72, 52, 34]} r={5} paint="accent-line" line={2.2} dash="5 5" />
		<On stand="on-paper">
			<MascotBehind at={[136, 62]} size={3.9} lean={5} look={[0.7, 0]} mouth="grin">
				<g transform="rotate(5 136 88)">
					<Box at={[104, 73, 64, 34]} r={6} paint="accent" />
					<Words lines={[[114, 88, 42], [114, 96, 26]]} paint="on" />
				</g>
			</MascotBehind>
		</On>
	</>
);

/** In the basket. */
const Shop: React.FC = () => (
	<>
		{([[-14, 10], [-14, 82], [204, 10], [204, 82]] as const).map(([x, y]) => (
			<React.Fragment key={`${x} ${y}`}>
				<Box at={[x, y, 50, 62]} r={7} paint="paper" />
				<Box at={[x + 7, y + 7, 36, 30]} r={5} paint="tint" />
				<Words lines={[[x + 7, y + 43, 28]]} paint="tint" />
				<Box at={[x + 7, y + 51, 18, 6]} r={3} paint="accent" />
			</React.Fragment>
		))}
		<MascotBehind at={[130, 48]} size={4.2} happy mouth="grin">
			<Shape d="M50 38H62Q67 38 68 43L82 106Q83 112 89 112H176" paint="ink-line" line={3.6} />
			<Shape d="M72 61H190L178 98H80Z" paint="paper" />
			<Shape d="M101 62L105 97M130 62V97M160 62L155 97M76 79H184" paint="tint-line" line={2.4} />
			<Shape d="M72 61H190L178 98H80Z" paint="ink-line" line={3.6} />
			<Dot at={[98, 126]} r={7.5} paint="ink-edged" line={3.6} />
			<Dot at={[166, 126]} r={7.5} paint="ink-edged" line={3.6} />
		</MascotBehind>
	</>
);

// =============================================================================
// BY KIND
// =============================================================================

type PoseOf<K extends CoverKind> = [(typeof COVERS)[K][number]] extends [never] ? 'only' : (typeof COVERS)[K][number];

/** Every drawing by its kind and pose: exactly those of COVERS, a kind without poses having the one. */
export const DRAWINGS: { readonly [K in CoverKind]: Readonly<Record<PoseOf<K>, React.FC>> } = {
	game: { hop: Hop, snake: Snake },
	chat: { answer: Answer, typing: Typing },
	files: { mark: Mark, stamp: StampedBill },
	figures: { bars: Bars, line: Line },
	pipeline: { only: Pipeline },
	endpoint: { only: Endpoint },
	image: { paint: Paint, pick: Pick },
	audio: { only: Sound },
	voice: { only: Voice },
	video: { only: Video },
	form: { only: Form },
	search: { only: Search },
	calendar: { only: Calendar },
	map: { only: Pin },
	tasks: { only: Tasks },
	shop: { only: Shop },
	screen: { page: Page, grid: Grid },
};
