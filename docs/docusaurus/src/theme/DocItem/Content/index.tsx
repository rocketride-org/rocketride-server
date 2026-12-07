import React, { useEffect, useRef, useState, type ReactNode } from 'react';
import clsx from 'clsx';
import Head from '@docusaurus/Head';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import { ThemeClassNames } from '@docusaurus/theme-common';
import { useDoc } from '@docusaurus/plugin-content-docs/client';
import { useLocation } from '@docusaurus/router';
import Heading from '@theme/Heading';
import MDXContent from '@theme/MDXContent';
import type { Props } from '@theme/DocItem/Content';
import { LuClipboard } from 'react-icons/lu';
import { SiMarkdown } from 'react-icons/si';
import { markdownUrl, withTrailingSlash } from '../../../lib/format.mjs';

/**
 * Renders the doc title ourselves so the View/Copy-as-Markdown controls can sit
 * directly beneath it (Docusaurus' default puts the title inside the MDX body,
 * leaving no DOM seam between it and the content). The body's leading `# Title`
 * is removed at build time (`src/lib/remark-strip-title.mjs`) to avoid a duplicate heading.
 *
 * @param props - The doc's MDX `children`.
 * @return The markdown container with a custom header and the rendered content.
 */
export default function DocItemContent({ children }: Props): ReactNode {
	const { metadata, frontMatter } = useDoc();
	const { pathname } = useLocation();
	const showActions = pathname !== '/';
	const { siteConfig } = useDocusaurusContext();
	// TechArticle for every doc page except the home page (which is the WebSite
	// node in the site-wide graph). The publisher points at the Organization @id
	// declared in docusaurus.config.ts headTags, so it resolves on the same page.
	const techArticle = showActions
		? {
				'@context': 'https://schema.org',
				'@type': 'TechArticle',
				headline: metadata.title,
				...(metadata.description ? { description: metadata.description } : {}),
				url: withTrailingSlash(new URL(metadata.permalink, siteConfig.url).href),
				inLanguage: 'en',
				...(metadata.lastUpdatedAt ? { dateModified: new Date(metadata.lastUpdatedAt).toISOString() } : {}),
				isPartOf: { '@id': `${siteConfig.url.replace(/\/$/, '')}/#website` },
				publisher: { '@id': 'https://rocketride.ai/#organization' },
			}
		: null;
	const mdUrl = markdownUrl(pathname);
	const [copied, setCopied] = useState(false);
	const copyTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

	// Clear a pending "Copied" reset if the component unmounts mid-window, so the
	// timer never fires against an unmounted component.
	useEffect(
		() => () => {
			if (copyTimeoutRef.current) clearTimeout(copyTimeoutRef.current);
		},
		[]
	);

	const copyMarkdown = async () => {
		// Best-effort: a failed fetch or a denied clipboard write should be a
		// silent no-op, not an unhandled rejection.
		try {
			const res = await fetch(mdUrl);
			if (!res.ok) return;
			const text = await res.text();
			await navigator.clipboard.writeText(text);
			// Reset any in-flight timer so rapid clicks don't stack timeouts.
			if (copyTimeoutRef.current) clearTimeout(copyTimeoutRef.current);
			setCopied(true);
			copyTimeoutRef.current = setTimeout(() => setCopied(false), 2000);
		} catch {
			/* clipboard unavailable or fetch failed — ignore */
		}
	};

	return (
		<div className={clsx(ThemeClassNames.docs.docMarkdown, 'markdown')}>
			{techArticle && (
				<Head>
					<script type="application/ld+json">{JSON.stringify(techArticle)}</script>
				</Head>
			)}
			{!frontMatter.hide_title && (
				<header className="rr-doc-header">
					<Heading as="h1">{metadata.title}</Heading>
					{showActions && (
						<div className="docs-md-actions">
							<a className="button button--secondary button--sm" href={mdUrl} target="_blank" rel="noopener noreferrer">
								<SiMarkdown className="docs-md-actions__icon" /> View as Markdown
							</a>
							<button type="button" className="button button--secondary button--sm" onClick={copyMarkdown}>
								<LuClipboard className="docs-md-actions__icon" /> {copied ? 'Copied' : 'Copy as Markdown'}
							</button>
						</div>
					)}
				</header>
			)}
			<MDXContent>{children}</MDXContent>
		</div>
	);
}
