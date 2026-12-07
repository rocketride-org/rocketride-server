import path from 'path';
import { themes as prismThemes } from 'prism-react-renderer';
import type { Config } from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';
import redirects, { createRedirects } from './redirects';
import remarkStripTitle from './src/lib/remark-strip-title.mjs';

// A CommonJS module, shared with the docs build scripts.
const { describePage } = require('./scripts/lib/description.js');

// Use Algolia DocSearch when credentials are present; otherwise fall back to the
// local search index (matches the previous site).
const algolia = process.env.ALGOLIA_APP_ID && process.env.ALGOLIA_API_KEY ? { appId: process.env.ALGOLIA_APP_ID, apiKey: process.env.ALGOLIA_API_KEY, indexName: process.env.ALGOLIA_INDEX_NAME || 'rocketride' } : null;

// This runs in Node.js - don't use client-side code here (browser APIs, JSX...).

// docs:gather assembles the content tree under build/docs-content and points us
// at it via ROCKETRIDE_DOCS_CONTENT. Falling back to a local ./content dir lets
// `pnpm build` work standalone after a gather has run.
const contentPath = process.env.ROCKETRIDE_DOCS_CONTENT || path.resolve(__dirname, 'content');

/** Whether a source file is a partial (a file or folder name starting with `_`), relative to the content tree. */
function isPartial(filePath: unknown): boolean {
	if (typeof filePath !== 'string') return false;
	return path.relative(contentPath, filePath).split(/[\\/]/).some((part) => part.startsWith('_'));
}

const config: Config = {
	title: 'RocketRide Documentation',
	tagline: 'Build, test and publish durable agents that scale in production.',
	favicon: 'img/rocketride-favicon.jpg',

	future: {
		v4: true,
	},

	url: 'https://docs.rocketride.ai/',
	baseUrl: '/',

	// GitHub Pages serves every page at its trailing-slash URL and 301s the
	// slashless one. Emitting slash URLs in the sitemap, canonical tags and
	// internal links removes that redirect from every crawl.
	trailingSlash: true,

	// Bing Webmaster site verification. Docusaurus injects this into every page's
	// <head> at build time, which is what Bing's crawler scans. Renders only on
	// docs.rocketride.ai (this package is built and deployed by .github/workflows/
	// docs.yml to GitHub Pages; the docs subpackage is NOT bundled into any
	// self-hosted RocketRide install, so the tag does not ride into other people's
	// deployments).
	//
	// The same tag verifies rocketride.org (Webflow head code) and
	// news.rocketride.ai (Ghost code injection); Bing issues one tag per account.
	// Public value, safe to commit: it proves domain ownership to Bing but grants
	// no capability by itself. Do not remove after verification succeeds -- removal
	// drops the verification per Bing's own guidance.
	headTags: [
		{
			tagName: 'meta',
			attributes: {
				name: 'msvalidate.01',
				content: '3A430890C971A1BA3BAEA33678904734',
			},
		},
		// Send the origin only on cross-origin requests. Security headers (HSTS,
		// nosniff, framing) cannot be set from HTML; GitHub Pages does not let us
		// set response headers (see the RR-211 note in the SEO report).
		{ tagName: 'meta', attributes: { name: 'referrer', content: 'strict-origin-when-cross-origin' } },
		// Point agents that read the head at the LLM index.
		{ tagName: 'link', attributes: { rel: 'alternate', type: 'text/plain', href: 'https://docs.rocketride.ai/llms.txt', title: 'llms.txt' } },
		// Site-wide structured data: the WebSite is this docs site, the
		// Organization is RocketRide (marketing site as url; cloud app and GitHub as sameAs).
		{
			tagName: 'script',
			attributes: { type: 'application/ld+json' },
			innerHTML: JSON.stringify({
				'@context': 'https://schema.org',
				'@graph': [
					{ '@type': 'WebSite', '@id': 'https://docs.rocketride.ai/#website', name: 'RocketRide', url: 'https://docs.rocketride.ai/', publisher: { '@id': 'https://rocketride.ai/#organization' } },
					{
						'@type': 'Organization',
						'@id': 'https://rocketride.ai/#organization',
						name: 'RocketRide',
						url: 'https://rocketride.ai/',
						sameAs: ['https://cloud.rocketride.ai/', 'https://github.com/rocketride-org'],
					},
				],
			}),
		},
	],

	// Inter for body + headings; Ubuntu Mono for the marketing-style uppercase
	// labels, buttons, and code (matches the cloud shell's --rr-font-mono).
	stylesheets: ['https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Ubuntu+Mono:wght@400;700&display=swap'],

	onBrokenLinks: 'throw',
	onBrokenMarkdownLinks: 'warn',

	// Migrated, co-located docs are CommonMark. Parsing .md as CommonMark (and
	// reserving MDX for .mdx) avoids JSX/expression pitfalls like `<128 GB` or
	// bare `{` in hand-written node prose.
	markdown: {
		format: 'detect',
		// Docusaurus takes the first source line of the first paragraph as the meta
		// description, which cuts hard-wrapped paragraphs mid-sentence. Pages
		// without a `description:` get one built from their whole first paragraph.
		// Partials (a file or folder name starting with `_`) are left alone: front
		// matter on a partial makes the MDX loader throw in CI.
		parseFrontMatter: async (params) => {
			const result = await params.defaultParseFrontMatter(params);
			if (!isPartial(params.filePath) && !result.frontMatter.description) {
				const description = describePage(result.content);
				if (description) result.frontMatter.description = description;
			}
			return result;
		},
	},

	i18n: {
		defaultLocale: 'en',
		locales: ['en'],
	},

	// Build metadata threaded through from `builder docs:build --version/--hash/...`.
	customFields: {
		version: process.env.DOCS_VERSION || '',
		hash: process.env.DOCS_HASH || '',
		stamp: process.env.DOCS_STAMP || '',
		saas: process.env.DOCS_SAAS === '1',
	},

	presets: [
		[
			'classic',
			{
				docs: {
					path: contentPath,
					routeBasePath: '/',
					sidebarPath: './sidebars.ts',
					showLastUpdateTime: true,
					// The theme renders the page title itself; drop the body's duplicate <h1>.
					beforeDefaultRemarkPlugins: [remarkStripTitle],
				},
				blog: false,
				sitemap: {
					// The search page is noindex with no content of its own.
					ignorePatterns: ['/search/**'],
					lastmod: 'date',
					changefreq: null,
					priority: null,
				},
				theme: {
					customCss: './src/css/custom.css',
				},
			} satisfies Preset.Options,
		],
	],

	// Local search only when Algolia is not configured (they conflict).
	themes: algolia
		? []
		: [
				[
					'@easyops-cn/docusaurus-search-local',
					{
						hashed: true,
						docsRouteBasePath: '/',
					},
				],
			],

	plugins: [['@docusaurus/plugin-client-redirects', { redirects, createRedirects }]],

	themeConfig: {
		...(algolia ? { algolia } : {}),
		// Site-wide social card (1200x630): docs title on the paper background.
		image: 'img/rocketride-social-card.png',
		// Default og:type; og:title, og:url and og:image come from each page.
		metadata: [{ property: 'og:type', content: 'website' }],
		// Follow the visitor's OS theme: respectPrefersColorScheme makes the
		// system `prefers-color-scheme` win on first visit. defaultMode is only the
		// fallback when the browser reports no preference; the manual toggle still
		// overrides and persists per-visitor.
		colorMode: {
			defaultMode: 'dark',
			respectPrefersColorScheme: true,
		},
		navbar: {
			title: '',
			hideOnScroll: false,
			logo: {
				alt: 'RocketRide',
				src: 'img/rocketride-logo-color.png',
				// Intrinsic ratio 1996x332 at the 1.75rem (28px) height set in custom.css.
				width: 168,
				height: 28,
				srcDark: 'img/rocketride-logo-white.png',
				href: 'https://rocketride.ai',
				target: '_self',
				className: 'navbar__logo--wordmark',
			},
			items: [
				{ to: '/', label: 'Home', position: 'left', className: 'navbar__link--colored' },
				{ type: 'custom-discord', href: 'https://discord.gg/PMXrtenMsY', label: 'Discord', position: 'right' },
				{ type: 'custom-githubStars', href: 'https://github.com/rocketride-org/rocketride-server', label: 'GitHub', position: 'right' },
			],
		},
		footer: {
			copyright: `© ${new Date().getFullYear()} RocketRide`,
		},
		prism: {
			theme: prismThemes.github,
			darkTheme: prismThemes.dracula,
		},
	} satisfies Preset.ThemeConfig,
};

export default config;
