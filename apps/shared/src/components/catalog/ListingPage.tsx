// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LISTING PAGE: one Catalog entry, on its own page
// =============================================================================
//
// Two columns on a computer: the head (the tile, the name, one sentence and
// the publisher) and the page's parts on the left; the action card on the
// right, staying in view. One column on a phone, the card under the head.
// Nothing has a box. Each part draws only on what the entry already carries,
// and a part with nothing to show is left out.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize from 'rehype-sanitize';
import { Check, Flag, Mail, Plus, Share2, Users } from 'lucide-react';
import { Banner, ConnectionPane, RocketRideMark, checkoutAppOf, getShellApi, readmeImageAllowed, useConnections } from 'shell';
import type { AppManifestEntry, ConnectionPaneRequest } from 'shell';
import type { AppRequestRecord } from 'rocketride';
import { aboutPublisherFor } from './aboutPublisher';
import { isAgentEntry } from './agentEntry';
import { USES_HEADING, USES_SOURCE } from './agentUses';
import { ConnectionUseLines } from './ConnectionUses';
import { dayOf, isOrgAdminOf, type CatalogRoute } from './catalogAction';
import { priceLine } from './catalogPrice';
import { firstGroupName, makerWords, planWords } from './catalogParts';
import { rowButtonOf } from './CatalogPartsView';
import { CatalogTileIcon } from './CatalogTileIcon';
import { addedByMe, factParts, fromWords, moreFrom } from './listingFacts';
import { ListingDevSection } from './ListingDevSection';
import { publisherOf, ROCKETRIDE_DEVELOPER_ID, type ListingEntry } from './listingPublisher';
import { PartsRow } from './PartsRow';
import { canShareEntry, ShareWithMenu } from './ShareWithMenu';
import { iconOf, type ICatalogPalette } from './palette';
import { useCatalogStyles } from './catalogStyles';

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link ListingPage}. */
export interface IListingPageProps {
	/** The listing's entry. */
	app: AppManifestEntry;
	/** Every catalog entry shown (More from picks from them). */
	entries: readonly AppManifestEntry[];
	/** The colours (the icon's image only; the page draws on the theme). */
	t: ICatalogPalette;
	/** The signed-in viewer; null or undefined signed out. */
	identity: unknown;
	/** Where the entry's action goes (catalogActionRoute). */
	route: CatalogRoute;
	/** The picker's label for an entry's action. */
	getCtaLabel: (app: AppManifestEntry) => string;
	/** The entry's action. */
	onCta: (app: AppManifestEntry) => void;
	/** When the viewer asked the workspace for this entry, while the request is open. */
	requestedAt?: string;
	/** Takes the viewer's open request back; set only while one is open. */
	onCancelRequest?: () => void;
	/** Takes the entry off the viewer's Desktop. */
	onRemove?: (app: AppManifestEntry) => void;
	/** Copies the listing's address. */
	onShare: (app: AppManifestEntry) => void;
	/** Opens another entry's listing (More from). */
	onOpen: (app: AppManifestEntry) => void;
	/** Whether the viewer has an open request for an entry (More from's buttons). */
	isRequested?: (app: AppManifestEntry) => boolean;
	/** True right after the entry was added here (Open pops once). */
	justAdded?: boolean;
	/** A warning under the card (an agent this host cannot open). */
	notice?: string;
	/** The viewer's workspace. */
	workspaceName?: string;
	/** True when the viewer belongs to more than one workspace (the line says where an add goes). */
	severalWorkspaces?: boolean;
	/** The viewer's workspace's developer id: its own listings offer no report. */
	viewerDeveloperId?: string;
	/** Where reports go; absent = no "Report this listing". */
	reportTo?: string;
	/** For an admin: the open requests for this entry, oldest first. */
	openRequests?: readonly AppRequestRecord[];
	/** The request being answered, if any (its buttons wait). */
	busyRequestId?: string | null;
	/** Approves a request. */
	onApprove?: (r: AppRequestRecord) => void;
	/** Declines a request. */
	onDecline?: (r: AppRequestRecord) => void;
}

/** The line under an admin's open requests. */
const REQUEST_HINT = 'Subscribing puts it on your Desktop. Share it with a team to put it on theirs.';

/**
 * The asker's initials: the first letters of the first two words of their name.
 *
 * @param r - The request.
 * @returns One or two letters.
 */
function initialsOf(r: AppRequestRecord): string {
	const words = r.displayName.trim().split(/\s+/).filter(Boolean);
	return (words.slice(0, 2).map((w) => w[0]).join('') || firstNameOf(r).slice(0, 1)).toUpperCase();
}

/**
 * The asker's first name: the account's own, else the first word of the name shown.
 *
 * @param r - The request.
 * @returns The first name.
 */
function firstNameOf(r: AppRequestRecord): string {
	return r.givenName?.trim() || r.displayName.trim().split(/\s+/)[0] || 'Someone';
}

const { ConnectionManager } = getShellApi();

/** The app that edits agents (Edit in RocketRide). */
const BUILDER_APP_ID = 'rocketride.pipeBuilder';

/** How long the opening rise plays before later changes repaint in place. */
const ENTER_MS = 600;

// =============================================================================
// PIECES
// =============================================================================

/**
 * The publisher's round mark: RocketRide's own mark, else the initials of
 * its public name on sand.
 *
 * @param props - The publisher's name and developer id, and the size.
 */
export const PublisherAvatar: React.FC<{ name: string; developerId: string; size: number }> = ({ name, developerId, size }) => {
	const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase() || '?';
	return (
		<span className={`rr-dk-pp-av${size >= 36 ? ' is-big' : ''}`} style={{ width: size, height: size }} aria-hidden="true">
			{developerId === ROCKETRIDE_DEVELOPER_ID ? <RocketRideMark size={Math.round(size * 0.6)} /> : initials}
		</span>
	);
};

/**
 * The README as the About part shows it: paragraphs, with the shell's rule
 * for images (only from our own store or inline; any other shows its alt
 * text, since a remote image would tell its host who opened the listing).
 *
 * @param props - The text and the folder its relative links resolve in.
 */
const ReadmeText: React.FC<{ text: string; base: string }> = ({ text, base }) => (
	<ReactMarkdown
		remarkPlugins={[remarkGfm]}
		rehypePlugins={[rehypeRaw, rehypeSanitize]}
		urlTransform={(url) => (url.startsWith('http') || url.startsWith('/') ? url : base + url.replace(/^\.\//, ''))}
		components={{
			img: ({ node: _node, src, alt, ...props }) =>
				readmeImageAllowed(typeof src === 'string' ? src : undefined) ? <img {...props} src={src} alt={alt} /> : <span title="Image not loaded">{alt || 'image'}</span>,
			// A <source>'s srcset is not vetted candidate by candidate: dropped, so a <picture> falls back to its checked <img>
			source: () => null,
			a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
		}}
	>
		{text}
	</ReactMarkdown>
);

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The listing page.
 *
 * @param props - {@link IListingPageProps}.
 */
export const ListingPage: React.FC<IListingPageProps> = (props) => {
	const { app, entries, t, identity, route, getCtaLabel, onCta, requestedAt, onCancelRequest, onRemove, onShare, onOpen, isRequested } = props;
	const { justAdded = false, notice, workspaceName, severalWorkspaces = false, viewerDeveloperId, reportTo } = props;
	const { openRequests = [], busyRequestId = null, onApprove, onDecline } = props;
	useCatalogStyles();
	const e = app as ListingEntry;
	const signedOut = !identity;
	const member = !!identity && !isOrgAdminOf(identity);
	const mine = e.rung === 'personal';
	const publisher = publisherOf(e);
	const group = firstGroupName(identity);

	// The opening rise plays once per listing
	const [entering, setEntering] = useState(true);
	useEffect(() => {
		setEntering(true);
		const id = window.setTimeout(() => setEntering(false), ENTER_MS);
		return () => window.clearTimeout(id);
	}, [app.id]);

	// The page starts at the top, with the focus on its name
	const titleRef = useRef<HTMLHeadingElement | null>(null);
	useEffect(() => {
		titleRef.current?.focus({ preventScroll: true });
		for (let at = titleRef.current?.parentElement; at; at = at.parentElement) {
			const y = getComputedStyle(at).overflowY;
			if (y === 'auto' || y === 'scroll') { at.scrollTop = 0; return; }
		}
		if (typeof document !== 'undefined' && document.scrollingElement) document.scrollingElement.scrollTop = 0;
	}, [app.id]);

	// After an ask or a cancel the focus moves to the control that took the button's place
	const requested = route === 'none' && !!requestedAt;
	const askedRef = useRef<HTMLDivElement | null>(null);
	const mainRef = useRef<HTMLButtonElement | null>(null);
	const lastRequested = useRef(requested);
	useEffect(() => {
		if (lastRequested.current === requested) return;
		lastRequested.current = requested;
		if (requested) askedRef.current?.focus();
		else mainRef.current?.focus();
	}, [requested]);

	// The README, fetched for the entry shown; the previous entry's text is cleared at once
	const readmePath = app.readme;
	const [readme, setReadme] = useState('');
	useEffect(() => {
		setReadme('');
		if (!readmePath || !readmePath.startsWith('/')) return;
		const controller = new AbortController();
		fetch(readmePath, { signal: controller.signal })
			.then((r) => (r.ok ? r.text() : ''))
			.then((text) => { if (!controller.signal.aborted) setReadme(text.trim()); })
			.catch(() => { if (!controller.signal.aborted) setReadme(''); });
		return () => controller.abort();
	}, [readmePath]);
	const readmeBase = readmePath ? readmePath.substring(0, readmePath.lastIndexOf('/') + 1) : '';

	// The reader's connections, for "you have one" in "What this agent uses"; not known (no words) signed out or until read
	const { status: connectionsStatus, connections } = useConnections();
	const usesConnections = !signedOut && connectionsStatus === 'ready' ? connections : null;
	// The connection screen opened by Add… beside one the reader lacks; null while closed
	const [addPane, setAddPane] = useState<ConnectionPaneRequest | null>(null);
	useEffect(() => setAddPane(null), [app.id]);

	const more = useMemo(() => (signedOut ? [] : moreFrom(e, entries as readonly ListingEntry[])), [e, entries, signedOut]);
	const facts = factParts(e, workspaceName);
	const about = aboutPublisherFor(e, { reportTo, viewerDeveloperId });

	// -- The action card ---------------------------------------------------------
	const on = !signedOut && !!app.onDesktop && route === 'open';
	const sub = e.mode === 'subscription';
	const ownCheckout = route === 'checkout' && checkoutAppOf(app).id === app.id;
	const lapsed = e.appStatus === 'canceled' || e.appStatus === 'past_due';
	const priceOnButton = ownCheckout && !lapsed;

	let main: React.ReactNode;
	if (requested) {
		main = (
			<div className="rr-dk-pp-asked">
				<div ref={askedRef} tabIndex={-1} className="rr-dk-pp-requested" role="status">
					<Check size={14} aria-hidden="true" />
					Requested · {dayOf(requestedAt as string)}
				</div>
				{onCancelRequest && (
					<button type="button" className="rr-dk-pp-cancel" onClick={onCancelRequest}>
						<span>Cancel request</span>
					</button>
				)}
			</div>
		);
	} else {
		const plus = route === 'add' || route === 'signin';
		let label = getCtaLabel(app);
		if (plus) label = 'Add';
		else if (route === 'open') label = 'Open';
		else if (ownCheckout) label = lapsed ? (e.appStatus === 'past_due' ? 'Fix payment' : 'Renew') : `Subscribe · ${priceLine(e, undefined, { signedOut: true })[0]}`;
		const name = plus && !signedOut ? `Add ${app.name} to ${group} on your Desktop` : undefined;
		main = (
			<button ref={mainRef} type="button" className={`rr-dk-pp-big${on && justAdded ? ' is-new' : ''}`} aria-label={name} disabled={route === 'none'} onClick={() => onCta(app)}>
				{plus && <Plus size={15} aria-hidden="true" />}
				{label}
			</button>
		);
	}

	// The line under the button: where it is, who put it there, the price in the viewer's words
	const bits: string[] = [];
	if (signedOut) bits.push(...priceLine(e, undefined, { signedOut: true }));
	else {
		if (on) {
			bits.push('On your Desktop');
			const from = fromWords(app.id, identity);
			if (from) bits.push(from);
		}
		if (sub && !mine) bits.push(...priceLine(e, workspaceName, { member, priceOnButton }));
		else if (!on && !mine) bits.push(...priceLine(e));
		if (route === 'add' && severalWorkspaces && workspaceName) bits.push(`Adds to ${workspaceName}`);
	}
	const note = signedOut ? 'You make a free account first, then it is added and you come back here.' : null;
	const removable = on && !!onRemove && addedByMe(app.id, identity);
	const editAgent = mine && isAgentEntry(app);
	// Add for a team: an admin, or a team member who may share, while the workspace holds the plan
	const forTeam = !signedOut && !mine && canShareEntry(app, identity);
	const [sharing, setSharing] = useState<{ el: HTMLElement; byKey: boolean } | null>(null);
	useEffect(() => setSharing(null), [app.id]);

	// An admin's open requests for it: who asked, for which team, and the answers
	const asked = !signedOut && !member && onApprove && onDecline && openRequests.length > 0 ? (
		<>
			{openRequests.map((r) => {
				const first = firstNameOf(r);
				const busy = busyRequestId === r.id;
				return (
					<div key={r.id} className="rr-dk-pp-req">
						<span className="rr-dk-pp-req-av" aria-hidden="true">{initialsOf(r)}</span>
						<div className="rr-dk-pp-req-main">
							<b>{first} asked for this</b>
							<span>{r.teamName ? `${r.teamName} · ${dayOf(r.createdAt)}` : dayOf(r.createdAt)}</span>
						</div>
						<button type="button" className="rr-dk-ct-btn is-ink" disabled={busy} onClick={() => onApprove(r)}>Approve</button>
						<button type="button" className="rr-dk-ct-btn" disabled={busy} onClick={() => onDecline(r)}>Decline</button>
					</div>
				);
			})}
			<p className="rr-dk-pp-hint">{REQUEST_HINT}</p>
		</>
	) : null;

	const card = (
		<aside className="rr-dk-pp-card rr-dk-ct-rise" aria-label={app.name}>
			<div>{main}</div>
			{bits.length > 0 && (
				<p className="rr-dk-pp-line">
					{bits.map((b, i) => (
						<React.Fragment key={b}>
							{i > 0 && <wbr />}
							<span className="rr-dk-pp-bit">{b}</span>
						</React.Fragment>
					))}
				</p>
			)}
			{note && <p className="rr-dk-pp-note">{note}</p>}
			{removable && (
				<p>
					<button type="button" className="rr-dk-ct-link" onClick={() => onRemove?.(app)}>Remove</button>
				</p>
			)}
			{notice && <Banner variant="warning">{notice}</Banner>}
			<div className="rr-dk-pp-second">
				<div>
					<button type="button" className="rr-dk-ct-btn" onClick={() => onShare(app)}>
						<Share2 size={14} aria-hidden="true" />
						Share
					</button>
					{forTeam && (
						<button
							type="button"
							className="rr-dk-ct-btn"
							aria-haspopup="menu"
							onClick={(ev) => {
								const el = ev.currentTarget;
								const byKey = ev.detail === 0;
								setSharing((now) => (now ? null : { el, byKey }));
							}}
						>
							<Users size={14} aria-hidden="true" />
							Add for a team
						</button>
					)}
					{editAgent && (
						<button type="button" className="rr-dk-ct-btn" onClick={() => ConnectionManager.getInstance().emit('shell:switchApp', { appId: BUILDER_APP_ID })}>
							<RocketRideMark size={14} />
							Edit in RocketRide
						</button>
					)}
				</div>
			</div>
		</aside>
	);

	// -- The page ------------------------------------------------------------------
	return (
		<div className={`rr-dk-ct${entering ? ' is-enter' : ''}`} style={{ fontFamily: t.font }}>
			{signedOut && (
				<div className="rr-dk-pp-public">
					<RocketRideMark size={20} />
					<b>RocketRide Catalog</b>
					<button type="button" className="rr-dk-ct-btn" onClick={() => onCta(app)}>Sign in</button>
				</div>
			)}
			<article className="rr-dk-pp-page">
				<header className="rr-dk-pp-head">
					<span className="rr-dk-pp-ic">
						<CatalogTileIcon src={iconOf(t, app)} size={72} tone={mine ? 'ink' : 'paper'} agent={isAgentEntry(app)} />
					</span>
					<div className="rr-dk-pp-title">
						<h1 ref={titleRef} tabIndex={-1}>{app.name}</h1>
						{app.description && <p className="rr-dk-pp-lead">{app.description}</p>}
						{publisher && (
							<div className="rr-dk-pp-by">
								<span className="rr-dk-pp-maker">
									<PublisherAvatar name={publisher.name} developerId={publisher.developerId} size={22} />
									{publisher.name}
								</span>
								{mine && !signedOut && <span className="rr-dk-pp-made">· Made by <b>you</b></span>}
							</div>
						)}
					</div>
				</header>
				{card}
				<div className="rr-dk-pp-main">
					{asked}
					{readme && (
						<section className="rr-dk-pp-sec">
							<h2>About</h2>
							<div className="rr-dk-pp-about">
								<ReadmeText text={readme} base={readmeBase} />
							</div>
						</section>
					)}
					{/* What this agent uses, after the README: drawn from the record the server keeps with the version, never from the README */}
					<section className="rr-dk-pp-sec">
						<h2>{USES_HEADING}</h2>
						<p className="rr-dk-pp-hint">{USES_SOURCE}</p>
						<ConnectionUseLines uses={app.uses} connections={usesConnections} onAdd={signedOut ? undefined : setAddPane} />
					</section>
					{facts.length > 0 && (
						<p className="rr-dk-pp-facts">
							{facts.map((f) => <span key={f}>{f}</span>)}
						</p>
					)}
					{publisher && (
						<section className="rr-dk-pp-sec">
							<h2>About the publisher</h2>
							<div className="rr-dk-pp-mk">
								<PublisherAvatar name={publisher.name} developerId={publisher.developerId} size={40} />
								<div className="rr-dk-pp-mk-top">
									<span className="rr-dk-pp-mk-name">{publisher.name}</span>
									{publisher.developerId && publisher.developerId !== publisher.name && <span className="rr-dk-pp-mk-id">Developer id {publisher.developerId}</span>}
								</div>
							</div>
							{about && (about.support || about.report) && (
								<p className="rr-dk-pp-mk-links">
									{about.support && (
										<a className="rr-dk-pp-mk-link" href={about.support.href} target={about.support.external ? '_blank' : undefined} rel={about.support.external ? 'noopener noreferrer' : undefined}>
											<Mail size={14} aria-hidden="true" />
											<span className="rr-dk-pp-u">Get help</span>
											<span className="rr-dk-pp-mk-addr">{about.support.text}</span>
										</a>
									)}
									{about.report && (
										<a className="rr-dk-pp-mk-link rr-dk-pp-report" href={about.report.href} title={about.report.title}>
											<Flag size={14} aria-hidden="true" />
											<span className="rr-dk-pp-u">Report this listing</span>
										</a>
									)}
								</p>
							)}
						</section>
					)}
					{!signedOut && <ListingDevSection app={app} />}
				</div>
			</article>
			{/* Add… beside a connection the reader lacks: the connection screen, over the page */}
			<ConnectionPane request={addPane} onClose={() => setAddPane(null)} />
			{sharing && (
				<ShareWithMenu
					app={app}
					anchor={sharing.el}
					byKey={sharing.byKey}
					identity={identity}
					icon={iconOf(t, app)}
					tone={mine ? 'ink' : 'paper'}
					onClose={() => setSharing(null)}
				/>
			)}
			{more.length > 0 && (
				<section className="rr-dk-pp-more">
					<h2>{mine ? 'More from you' : `More from ${publisher?.name ?? ''}`}</h2>
					<div className="rr-dk-ct-rows">
						{more.map((x, i) => {
							const b = rowButtonOf(x, { identity, group, isRequested, getCtaLabel, onOpen, onCta });
							const plan = isRequested?.(x) ? null : planWords(x as ListingEntry);
							return (
								<PartsRow
									key={x.id}
									app={x}
									icon={iconOf(t, x)}
									tone={(x as ListingEntry).rung === 'personal' ? 'ink' : 'paper'}
									agent={isAgentEntry(x)}
									maker={makerWords(x as ListingEntry)}
									status={plan ? { words: plan, act: true } : null}
									label={b.label}
									action={b.action}
									actionName={b.name}
									index={i}
									onOpen={onOpen}
									onAct={b.act}
								/>
							);
						})}
					</div>
				</section>
			)}
		</div>
	);
};
