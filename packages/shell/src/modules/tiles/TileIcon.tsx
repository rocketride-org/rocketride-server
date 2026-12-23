// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE ICON: an app's or agent's icon, as every Desktop surface draws it
// =============================================================================
//
// One shape everywhere (the Desktop, the Catalog, a listing, Find, the bell):
// a square with corners a quarter of its size. Ink for an app made inside the
// workspace (ink tile, light glyph, no ring); paper for everything else
// (light tile, dark glyph, a hairline ring and a small shadow). The app's own
// image is drawn when it has one; otherwise a neutral glyph at 44% of the
// size, never a coloured letter.

import React, { useEffect, useRef, useState, type CSSProperties } from 'react';
import { AppWindow, Workflow } from 'lucide-react';
import { EASE } from '../../themes/styles';

/** The two looks of a tile icon. */
export type TileIconTone = 'ink' | 'paper';

/** Props for {@link TileIcon}. */
export interface TileIconProps {
	/** The icon's size in px (width and height). */
	size: number;
	/** The image to draw; absent, the glyph. */
	src?: string;
	/** Ink or paper (default paper). */
	tone?: TileIconTone;
	/** An agent (a published pipeline) gets the agent glyph. */
	agent?: boolean;
	/** Dimmed and grey (a paid app whose plan ended). */
	dim?: boolean;
	/** Extra styles on the square. */
	style?: CSSProperties;
}

/**
 * An app's tone: ink for one made inside the workspace (not public, or
 * published under the workspace's developer id), paper otherwise.
 *
 * @param app - The app's id and, when known, its audience flag.
 * @param developerId - The workspace's developer id, when known.
 * @returns The tone.
 */
export function tileToneOf(app: { id: string; public?: boolean }, developerId?: string | null): TileIconTone {
	return app.public === false || (!!developerId && app.id.startsWith(`${developerId}.`)) ? 'ink' : 'paper';
}

/**
 * Whether the person asked for less motion, read at each draw.
 *
 * @returns True under reduced motion.
 */
function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * An app's or agent's icon.
 *
 * @param props - See {@link TileIconProps}.
 * @returns The icon.
 */
export function TileIcon({ size, src, tone = 'paper', agent = false, dim = false, style }: TileIconProps): React.ReactElement {
	const [loaded, setLoaded] = useState(false);
	const imgRef = useRef<HTMLImageElement | null>(null);
	// A cached image may not fire onLoad
	useEffect(() => {
		const el = imgRef.current;
		if (el && el.complete && el.naturalWidth > 0) setLoaded(true);
	}, [src]);

	const ink = tone === 'ink';
	const still = reducedMotion();
	const Glyph = agent ? Workflow : AppWindow;
	return (
		<span
			aria-hidden="true"
			style={{
				display: 'inline-flex',
				alignItems: 'center',
				justifyContent: 'center',
				flex: 'none',
				width: size,
				height: size,
				borderRadius: size * 0.25,
				overflow: 'hidden',
				boxSizing: 'border-box',
				backgroundColor: ink ? 'var(--rr-text-primary)' : 'var(--rr-bg-card)',
				color: ink ? 'var(--rr-bg-default)' : 'var(--rr-text-primary)',
				boxShadow: ink ? 'none' : '0 0 0 1px var(--rr-border), 0 1px 2px var(--rr-shadow-widget)',
				transition: still ? 'none' : `opacity .25s ${EASE}`,
				...(dim ? { opacity: 0.42, filter: 'grayscale(1)', WebkitFilter: 'grayscale(1)' } : null),
				...style,
			}}
		>
			{src ? (
				<img
					ref={imgRef}
					src={src}
					alt=""
					loading="lazy"
					decoding="async"
					onLoad={() => setLoaded(true)}
					onError={() => setLoaded(true)}
					style={{ width: '100%', height: '100%', objectFit: 'cover', opacity: loaded ? 1 : 0, transition: still ? 'none' : 'opacity .3s ease' }}
				/>
			) : (
				<Glyph size={Math.round(size * 0.44)} />
			)}
		</span>
	);
}
