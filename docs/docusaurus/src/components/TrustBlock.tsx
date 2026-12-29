import React, { type ReactNode } from 'react';
import { useDoc } from '@docusaurus/plugin-content-docs/client';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';

const REPO = 'https://github.com/rocketride-org/rocketride-server';
const SUPPORT_EMAIL = 'support@rocketride.ai';

/**
 * Who maintains this page, when it was last updated, where its source is and how
 * to reach someone. Lives inside the page body, because search and AI crawlers
 * read the main content and skip the site footer. Every value comes from the page
 * itself or from the repo's version files at build time, so the block cannot drift out of date.
 *
 * @return The block for a docs page, or nothing for the home page.
 */
export default function TrustBlock(): ReactNode {
	const { metadata, frontMatter } = useDoc();
	const { siteConfig } = useDocusaurusContext();
	if (metadata.permalink === '/') return null;
	const { engineVersion, tsClientVersion, pyClientVersion } = siteConfig.customFields as { engineVersion: string; tsClientVersion: string; pyClientVersion: string };
	// Guide pages carry source_path; node pages carry source_url, an absolute GitHub link.
	const fm = frontMatter as { source_path?: string; source_url?: string };
	const source = fm.source_path ?? fm.source_url?.replace(/^.*\/(?:tree|blob)\/[^/]+\//, '');
	const sourceHref = fm.source_path ? `${REPO}/blob/develop/${fm.source_path}` : fm.source_url;
	const updated = metadata.lastUpdatedAt
		? new Date(metadata.lastUpdatedAt).toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' })
		: null;
	return (
		<aside className="rr-trust" aria-label="About this page">
			<p>
				<strong>Maintained by</strong> the RocketRide team. <Link to="/support/about-these-docs">How these docs are written and checked</Link>.
			</p>
			<p>
				{updated && (
					<>
						<strong>Last updated</strong> {updated}.{' '}
					</>
				)}
				Written for RocketRide engine {engineVersion}, the Python client {pyClientVersion} and the TypeScript client {tsClientVersion}.
			</p>
			<p>
				{source && (
					<>
						<strong>Source:</strong> <a href={sourceHref}>{source}</a> on GitHub, MIT licensed.{' '}
					</>
				)}
				<strong>Found a mistake?</strong> <a href={`${REPO}/issues/new/choose`}>Open an issue</a> or ask in{' '}
				<a href="https://discord.gg/PMXrtenMsY">Discord</a>. Report a security problem privately, as the <Link to="/support/security-policy">Security Policy</Link> says, not in an issue or Discord. <strong>Contact:</strong> <a href={`mailto:${SUPPORT_EMAIL}`}>{SUPPORT_EMAIL}</a>.
			</p>
		</aside>
	);
}
