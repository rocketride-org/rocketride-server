// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import React, { Suspense, lazy, type CSSProperties } from 'react';
import ReactMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize';
import { ChartRenderer } from './ChartRenderer';
import type { CodeHighlighterProps } from './CodeHighlighter';
import { isArtifactUrl, pageOrigin, readmeImageAllowed } from '../../../util/artifactUrl';

// The README image rule lives with the artifact-path check; re-exported here for its callers
export { readmeImageAllowed };

const S = {
	wrapper: {
		fontSize: 13,
		lineHeight: 1.6,
		color: 'var(--rr-text-primary)',
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	iframe: {
		width: '100%',
		minHeight: 300,
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
		backgroundColor: 'var(--rr-bg-paper)',
	} as CSSProperties,

	table: {
		width: '100%',
		borderCollapse: 'collapse' as const,
		margin: '8px 0',
		fontSize: 12,
	} as CSSProperties,

	tableWrapper: {
		overflowX: 'auto' as const,
		margin: '6px 0',
	} as CSSProperties,

	inlineCode: {
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		borderRadius: 3,
		padding: '1px 4px',
		fontSize: 12,
		fontFamily: 'var(--rr-font-mono, monospace)',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	// The highlighter theme's own box, so nothing moves when the colors arrive
	plainCode: {
		margin: 0,
		padding: '1em',
		borderRadius: 6,
		overflow: 'auto',
		background: 'hsl(220, 13%, 18%)',
		color: 'hsl(220, 14%, 71%)',
		fontFamily: '"Fira Code", "Fira Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace',
		lineHeight: 1.5,
		tabSize: 2,
		whiteSpace: 'pre',
	} as CSSProperties,

	blockquote: {
		borderLeft: '3px solid var(--rr-brand)',
		paddingLeft: 12,
		margin: '6px 0',
		color: 'var(--rr-text-secondary)',
		fontStyle: 'italic',
	} as CSSProperties,

	link: {
		color: 'var(--rr-text-link)',
		textDecoration: 'none',
	} as CSSProperties,

	// An image never grows past the column it sits in; its declared width
	// holds up to that, and its height follows its aspect ratio.
	image: {
		maxWidth: '100%',
		height: 'auto',
	} as CSSProperties,

	blockedImage: {
		border: '1px dashed var(--rr-border)',
		borderRadius: 3,
		padding: '0 4px',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	th: { padding: '6px 10px', borderBottom: '1px solid var(--rr-border)', textAlign: 'left', fontWeight: 600, fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
	td: { padding: '6px 10px', borderBottom: '1px solid var(--rr-border)', fontSize: 12 } as CSSProperties,

	// inheritText: the host styles its own text, so the wrapper sets none of
	// it and paragraphs, tables and code take color and size from the container
	wrapperInherit: {} as CSSProperties,
	paragraph: { margin: '4px 0', color: 'var(--rr-text-primary)' } as CSSProperties,
	paragraphInherit: { margin: '4px 0' } as CSSProperties,
	tableInherit: { width: '100%', borderCollapse: 'collapse' as const, margin: '8px 0' } as CSSProperties,
	thInherit: { padding: '6px 10px', borderBottom: '1px solid var(--rr-border)', textAlign: 'left', fontWeight: 600 } as CSSProperties,
	tdInherit: { padding: '6px 10px', borderBottom: '1px solid var(--rr-border)' } as CSSProperties,
	inlineCodeInherit: {
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		borderRadius: 3,
		padding: '1px 4px',
		fontFamily: 'var(--rr-font-mono, monospace)',
	} as CSSProperties,
};

/** A code block without colors: shown while the highlighter loads, and kept if it cannot. */
const PlainCode = ({ code, fontSize }: CodeHighlighterProps) => (
	<div style={{ ...S.plainCode, fontSize }}>
		<code style={{ fontFamily: 'inherit' }}>{code}</code>
	</div>
);

const CodeHighlighter = lazy<React.ComponentType<CodeHighlighterProps>>(() => import('./CodeHighlighter').catch(() => ({ default: PlainCode })));

const HTML_WRAPPER = (body: string) => `<!DOCTYPE html><html><head><meta charset="UTF-8"><style>body{margin:0;padding:16px;font-family:system-ui,sans-serif;}</style></head><body>${body}</body></html>`;

/**
 * Sanitize schema: the default (GitHub) schema only admits http/https image
 * sources, but hosts with no filesystem access (VS Code webviews) pre-read
 * local images and inline them as data: URIs — admit data: for img src, and
 * keep the width/height sizing attributes the default schema strips. A data:
 * src cannot execute script from an <img>, so the widening is inert.
 */
const SANITIZE_SCHEMA = {
	...defaultSchema,
	protocols: {
		...defaultSchema.protocols,
		src: [...(defaultSchema.protocols?.src ?? []), 'data'],
	},
	attributes: {
		...defaultSchema.attributes,
		img: [...(defaultSchema.attributes?.img ?? []), 'width', 'height'],
	},
};
// =============================================================================
// URL RESOLUTION AND ADMISSION
// =============================================================================

/** The slice of a hast node the base resolver touches (structural; no `hast` type dependency). */
interface HastNodeLike {
	type: string;
	tagName?: string;
	properties?: Record<string, unknown>;
	children?: HastNodeLike[];
}

/** A URL that names a scheme (`https:`, `data:`, `javascript:`, ...). */
const HAS_SCHEME = /^[a-z][a-z0-9+.-]*:/i;


/**
 * Resolves a relative URL against the renderer's base URL with `new URL(rel,
 * base)` semantics. A path-only base keeps the result path-only (the page
 * origin stays implicit, so the same-origin admit rule still sees a path);
 * an absolute base gives an absolute result. Scheme-bearing, fragment-only
 * and empty URLs are returned untouched; without a base nothing changes.
 *
 * @param url - The URL as written in the markdown.
 * @param baseUrl - The document the markdown came from (its directory is the base).
 * @returns The resolved URL.
 */
function resolveAgainstBase(url: string, baseUrl?: string): string {
	if (!baseUrl || !url || url.startsWith('#') || HAS_SCHEME.test(url)) return url;
	try {
		// Step 1: anchor a path-only base on the page origin (any origin does
		// for a path-only result; the placeholder never leaks into it)
		const baseIsAbsolute = HAS_SCHEME.test(baseUrl);
		const anchor = new URL(baseIsAbsolute ? baseUrl : new URL(baseUrl, pageOrigin() ?? 'http://localhost').href);
		const resolved = new URL(url, anchor);
		// Step 2: a result on another origin (a scheme-relative `//cdn/...`
		// carries an authority) keeps its host: absolute with an absolute base,
		// scheme-relative with a path-only one so the placeholder scheme never leaks
		if (resolved.origin !== anchor.origin) return baseIsAbsolute ? resolved.href : `//${resolved.host}${resolved.pathname}${resolved.search}${resolved.hash}`;
		// Step 3: a same-origin result takes the shape the base had
		return baseIsAbsolute ? resolved.href : `${resolved.pathname}${resolved.search}${resolved.hash}`;
	} catch {
		return url;
	}
}

/**
 * A rehype plugin (unified attacher: `[rehypeResolveBase, baseUrl]`) that
 * resolves every relative `img src` and `a href` against the base URL BEFORE
 * the sanitizer runs, so the sanitizer judges the URL that will actually be
 * fetched.
 *
 * @param baseUrl - The base; without one the plugin is a no-op.
 * @returns The transformer.
 */
function rehypeResolveBase(baseUrl?: string): (tree: HastNodeLike) => void {
	return (tree: HastNodeLike): void => {
		if (!baseUrl) return;
		const walk = (node: HastNodeLike): void => {
			const props = node.properties;
			if (node.type === 'element' && props) {
				if (node.tagName === 'img' && typeof props.src === 'string') props.src = resolveAgainstBase(props.src, baseUrl);
				if (node.tagName === 'a' && typeof props.href === 'string') props.href = resolveAgainstBase(props.href, baseUrl);
			}
			for (const child of node.children ?? []) walk(child);
		};
		walk(tree);
	};
}

/**
 * react-markdown's OWN url sanitizer runs independently of rehype-sanitize
 * and empties every src/href outside http(s)/irc/mailto/xmpp — including
 * the data: URIs the README preview inlines, so the widened sanitize schema
 * alone never sees them. Pass data:image/* and same-origin artifact paths
 * through untouched; every other scheme keeps the stock transform, so
 * scriptable URLs stay blocked.
 */
const urlTransform = (url: string): string => (url.startsWith('data:image/') || isArtifactUrl(url) ? url : (defaultUrlTransform(url) ?? ''));

/**
 * The link schemes the anchor renderer follows; artifact paths are admitted
 * beside them. `tel:` never reaches it: the sanitize schema's href protocols
 * (http, https, irc, ircs, mailto, xmpp) drop it first, so a tel link shows as
 * text in both modes.
 */
const SAFE_LINK_SCHEME = /^(https?|mailto|tel):/i;

/**
 * The href the anchor renderer follows, or undefined for a link it keeps as
 * text: a safe scheme, a same-origin artifact path, or a scheme-relative
 * `//host/...` (a network-path reference can only ever resolve to http(s))
 * given the page's scheme — https where the page is not http(s) itself (a
 * VS Code webview), so the host stays reachable.
 *
 * @param href - The href as resolved.
 * @returns The href to follow, or undefined.
 */
function followableHref(href: string | undefined): string | undefined {
	if (!href) return undefined;
	if (SAFE_LINK_SCHEME.test(href) || isArtifactUrl(href)) return href;
	if (href.startsWith('//')) {
		const pageScheme = typeof window !== 'undefined' ? window.location?.protocol : undefined;
		return `${pageScheme && /^https?:$/.test(pageScheme) ? pageScheme : 'https:'}${href}`;
	}
	return undefined;
}

/** Turns raw HTML nodes into text, so untrusted markup shows literally instead of being parsed. */
const rehypeRawAsText = () => (tree: any) => {
	const walk = (node: any): void => {
		for (const child of node.children ?? []) {
			if (child.type === 'raw') child.type = 'text';
			else walk(child);
		}
	};
	walk(tree);
};

/**
 * Untrusted mode's stand-in for an image: its alt text (or "image" when it has
 * none) in a marked span, so nothing is fetched and an image-only link still
 * has visible text.
 */
const BlockedImage = ({ alt }: any) => (
	<span title="Image not loaded" style={S.blockedImage}>
		{alt || 'image'}
	</span>
);


export interface MarkdownRendererProps {
	content: string;
	/**
	 * The URL of the document the markdown came from (a served README);
	 * relative image sources and links resolve against its directory.
	 */
	baseUrl?: string;
	/**
	 * Content from a source the host does not control (model output, tool or
	 * pipeline data). Raw HTML shows as text, images show only their alt text
	 * so nothing is fetched, and html blocks show as code. Charts still draw:
	 * a chartjs block is JSON on a canvas and cannot fetch. Links still render
	 * and need a click: http(s), mailto and same-origin artifact paths.
	 */
	untrusted?: boolean;
	/**
	 * For a host that styles its own text (a canvas note with its own colors
	 * and sizes): the text takes its color and size from the container, and
	 * a code block keeps its typeface but not its size.
	 */
	inheritText?: boolean;
	/**
	 * A document a third party published (a store listing's README): its HTML
	 * renders sanitized, but an image loads only from our artifact store or as
	 * an inline data:image (any other shows its alt text), and html blocks show
	 * as code. Charts still draw. `untrusted`, when also set, wins.
	 */
	readme?: boolean;
}

export const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({ content, baseUrl, untrusted = false, inheritText = false, readme = false }) => (
	<div style={inheritText ? S.wrapperInherit : S.wrapper}>
		<ReactMarkdown
			remarkPlugins={[remarkGfm]}
			rehypePlugins={[untrusted ? rehypeRawAsText : rehypeRaw, [rehypeResolveBase, baseUrl], [rehypeSanitize, SANITIZE_SCHEMA]]}
			urlTransform={urlTransform}
			components={{
				// react-markdown 10 hands every renderer its hast `node`: it is dropped
				// before the spread, or it lands on the element as node="[object Object]"
				pre: ({ node, children, ...rest }: any) => {
					// A block with a language draws its own box (the highlighter, a chart, an
					// HTML frame), so it skips the <pre>. Decided on the hast child: the React
					// child's type is the code renderer, never the string 'code'. A block with
					// no language, and a raw <pre>, keep the <pre> and their line breaks
					const child = (node?.children ?? []).find((c: any) => c.type === 'element');
					const classes: unknown[] = child?.tagName === 'code' ? (child.properties?.className ?? []) : [];
					if (classes.some((c) => String(c).startsWith('language-'))) return <>{children}</>;
					return <pre {...rest}>{children}</pre>;
				},
				code: ({ node: _node, className, children, ...rest }: any) => {
					const match = /language-(\w+)/.exec(className ?? '');
					const lang = match?.[1];
					const text = String(children ?? '');
					// react-markdown 10 passes no `inline` flag. A code span has no language
					// class and no newline (CommonMark turns its line endings into spaces); a
					// block's text, fenced or indented, always ends in one
					const inline = !/\blanguage-/.test(className ?? '') && !text.includes('\n');
					const code = text.replace(/\n$/, '');

					if (!inline && lang === 'html' && !untrusted && !readme) {
						const isDoc = code.trim().startsWith('<!DOCTYPE') || code.trim().startsWith('<html');
						return <iframe srcDoc={isDoc ? code : HTML_WRAPPER(code)} sandbox="allow-scripts" title="Rendered HTML" style={S.iframe} />;
					}

					// A chart stays on in untrusted mode: its fence is JSON only (function
					// strings stripped), drawn on a canvas, so nothing in it can fetch
					if (!inline && lang === 'chartjs') return <ChartRenderer config={code} />;

					if (!inline && lang) {
						const block = { code, lang, fontSize: inheritText ? 'inherit' : 12 };
						return (
							<Suspense fallback={<PlainCode {...block} />}>
								<CodeHighlighter {...block} />
							</Suspense>
						);
					}

					return (
						<code style={inline ? (inheritText ? S.inlineCodeInherit : S.inlineCode) : undefined} className={className} {...rest}>
							{children}
						</code>
					);
				},
				table: ({ children }: any) => (
					<div style={S.tableWrapper}>
						<table style={inheritText ? S.tableInherit : S.table}>{children}</table>
					</div>
				),
				th: ({ children }: any) => <th style={inheritText ? S.thInherit : S.th}>{children}</th>,
				td: ({ children }: any) => <td style={inheritText ? S.tdInherit : S.td}>{children}</td>,
				a: ({ href, children }: any) => {
					// Only safe URL schemes, same-origin artifact paths and
					// scheme-relative hosts — never javascript:, data:, vbscript: etc.
					const safeHref = followableHref(href);
					return (
						<a href={safeHref} target="_blank" rel="noopener noreferrer" style={S.link} onMouseEnter={(e) => (e.currentTarget.style.textDecoration = 'underline')} onMouseLeave={(e) => (e.currentTarget.style.textDecoration = 'none')}>
							{children}
						</a>
					);
				},
				blockquote: ({ children }: any) => <blockquote style={S.blockquote}>{children}</blockquote>,
				img: ({ node: _node, ...rest }: React.ImgHTMLAttributes<HTMLImageElement> & { node?: unknown }) => <img {...rest} style={S.image} />,
				ul:({ children }: any) => <ul style={{ margin: '6px 0', paddingLeft: 20 }}>{children}</ul>,
				ol: ({ children }: any) => <ol style={{ margin: '6px 0', paddingLeft: 20 }}>{children}</ol>,
				p: ({ children }: any) => <p style={inheritText ? S.paragraphInherit : S.paragraph}>{children}</p>,
				// A published document: images from our artifact store or inline only. A <source>
				// is dropped (a srcset's candidates are not vetted one by one), so a <picture>
				// falls back to its checked <img>.
				...(readme && {
					img: ({ node: _node, src, alt, ...rest }: React.ImgHTMLAttributes<HTMLImageElement> & { node?: unknown }) =>
						readmeImageAllowed(typeof src === 'string' ? src : undefined) ? <img {...rest} src={src} alt={alt} style={S.image} /> : <BlockedImage alt={alt} />,
					source: () => null,
				}),
				// Last, so no img renderer above can take its place in untrusted mode.
				...(untrusted && { img: BlockedImage }),
			}}
		>
			{content}
		</ReactMarkdown>
	</div>
);
