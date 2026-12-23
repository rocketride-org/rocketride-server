// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * EndpointInfoModal — Plain React modal showing endpoint configuration details.
 *
 * Displays the endpoint URL and address, the minted key for the endpoint,
 * and the call examples the API Params page shows (JavaScript / TypeScript /
 * Python / HTTP, with the pipeline's parameters). No
 * credential rides a URL (plan §2.4); the node's front end opens from the
 * node's own button, not from here (plan §3.6).
 */

import React, { ReactElement, useState } from 'react';
import { createPortal } from 'react-dom';
import type { IEndpointInfo, OpenToolHandler } from './PipelineActions';
import type { IOpenToolNote } from './openTool';
import { CallExamples } from '../../panels/params/CallExamplesBlock';
import type { ICallExampleParam } from '../../panels/params/callExamples';
import { acceptedLanes } from '../../panels/params/callBody';
import { currentAccountOf } from '../../developerRequired';
import { serverHasNoAccountKeys, type EndpointKeyMinter, type IMintedEndpointKey } from './endpointKey';
import { Button, commonStyles, ConnectionManager } from 'shell';

// =============================================================================
// Styles
// =============================================================================

import type { CSSProperties } from 'react';

const styles: Record<string, CSSProperties> = {
	overlay: commonStyles.overlay,

	modal: {
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: '8px',
		width: '100%',
		maxWidth: '780px',
		maxHeight: '90vh',
		display: 'flex',
		flexDirection: 'column',
		overflow: 'hidden',
		boxShadow: '0 8px 32px var(--rr-shadow-widget)',
	},

	header: {
		...commonStyles.cardHeader,
		borderRadius: '8px 8px 0 0',
	},

	title: {
		fontSize: '14px',
		fontWeight: 600,
		color: 'var(--rr-text-primary, inherit)',
	},

	closeBtn: {
		background: 'none',
		border: 'none',
		color: 'var(--rr-text-secondary)',
		fontSize: '18px',
		cursor: 'pointer',
		padding: '4px 8px',
		borderRadius: '4px',
	},

	body: {
		padding: '20px',
		overflowY: 'auto',
		flex: 1,
		minHeight: 0,
	},

	configItem: {
		marginBottom: '16px',
	},
	envRow: {
		display: 'flex',
		alignItems: 'center',
		gap: '8px',
		marginBottom: '10px',
	},
	envLabel: {
		fontSize: '11px',
		fontWeight: 600,
		color: 'var(--rr-text-secondary)',
	},
	envBadgeLocal: {
		fontSize: '10px',
		fontWeight: 700,
		padding: '2px 6px',
		borderRadius: '10px',
		backgroundColor: 'color-mix(in srgb, var(--rr-color-warning) 15%, transparent)',
		color: 'var(--rr-color-warning)',
		border: '1px solid color-mix(in srgb, var(--rr-color-warning) 35%, transparent)',
	},
	envBadgeProd: {
		fontSize: '10px',
		fontWeight: 700,
		padding: '2px 6px',
		borderRadius: '10px',
		backgroundColor: 'color-mix(in srgb, var(--rr-color-success) 15%, transparent)',
		color: 'var(--rr-color-success)',
		border: '1px solid color-mix(in srgb, var(--rr-color-success) 35%, transparent)',
	},
	envHint: {
		fontSize: '11px',
		color: 'var(--rr-text-disabled)',
		marginBottom: '14px',
		lineHeight: 1.45,
	},
	testBox: {
		marginTop: '14px',
		padding: '10px',
		backgroundColor: 'var(--rr-bg-surface-alt, var(--rr-bg-paper))',
		border: '1px solid var(--rr-border)',
		borderRadius: '4px',
	},
	testTitle: {
		...commonStyles.labelUppercase,
		marginBottom: '8px',
	},
	curlBlock: {
		fontSize: '11px',
		...commonStyles.fontMono,
		lineHeight: 1.45,
		color: 'var(--rr-text-primary, inherit)',
		whiteSpace: 'pre-wrap',
		wordBreak: 'break-word',
		marginBottom: '8px',
	},
	testActions: {
		display: 'flex',
		gap: '8px',
		flexWrap: 'wrap',
		marginTop: '12px',
	},
	integrationCodeScroll: {
		maxHeight: '220px',
		overflow: 'auto',
		padding: '10px',
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: '4px',
	},

	configLabel: {
		...commonStyles.labelUppercase,
		marginBottom: '6px',
	},

	configValueRow: {
		display: 'flex',
		alignItems: 'center',
		gap: '8px',
		minHeight: '32px',
		paddingLeft: '28px',
	},

	configValueLink: {
		flex: 1,
		...commonStyles.textEllipsis,
	},

	link: {
		color: 'var(--rr-text-link)',
		textDecoration: 'none',
		fontSize: '12px',
	},

	configValue: {
		flex: 1,
		fontSize: '12px',
		color: 'var(--rr-text-primary, inherit)',
		...commonStyles.fontMono,
		...commonStyles.textEllipsis,
	},

	iconBtn: {
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: '4px 8px',
		borderRadius: '3px',
		border: '1px solid var(--rr-border)',
		cursor: 'pointer',
		backgroundColor: 'transparent',
		color: 'var(--rr-text-secondary)',
		fontSize: '11px',
		fontWeight: 500,
		whiteSpace: 'nowrap',
	},

	iconBtnSuccess: {
		backgroundColor: 'var(--rr-accent)',
		borderColor: 'var(--rr-accent)',
		color: 'var(--rr-fg-button)',
	},

	securityNote: {
		marginTop: '16px',
		padding: '10px 12px',
		background: 'color-mix(in srgb, var(--rr-color-warning) 10%, transparent)',
		borderLeft: '3px solid var(--rr-color-warning)',
		borderRadius: '4px',
		fontSize: '11px',
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.5,
	},
};

// =============================================================================
// Types
// =============================================================================

interface IEndpointInfoModalProps {
	/** Endpoint configuration data. */
	endpointInfo: IEndpointInfo | null;
	/** Whether the modal is open. */
	isOpen: boolean;
	/** Handler to close the modal. */
	onClose: () => void;
	/** Handler to open external URLs. */
	onOpenLink?: (url: string, displayName?: string) => void;
	/** The source's front end, when the note names one (a chat/dropper source; plan 3.6). */
	tool?: IOpenToolNote;
	/** Opens that front end; absent = the host has no tool workbench. */
	onOpenTool?: OpenToolHandler;
	/** Display name for the source node (used as the tab title when opening links). */
	displayName?: string;
	/** Host to replace {host} placeholders in all values. */
	host?: string;
	/** Mints the owner's scoped key for this endpoint (plan §2.4). Absent = the host cannot mint keys. */
	onCreateEndpointKey?: EndpointKeyMinter;
	/** The pipeline's public parameters, each with the value the call examples pass; absent = none shown. */
	params?: ICallExampleParam[];
	/** The lanes the source accepts (its service's declaration, narrowed by the pipeline's wiring), which decide the HTTP example's body; absent = unknown. */
	lanes?: readonly string[];
}

// =============================================================================
// Helpers
// =============================================================================

/** Replaces {host} placeholders in all string values of the endpoint info. */
function processEndpointInfo(info: IEndpointInfo, host?: string): IEndpointInfo {
	if (!host) return info;
	const processed = { ...info };
	for (const key of Object.keys(processed) as (keyof IEndpointInfo)[]) {
		const value = processed[key];
		if (typeof value === 'string') {
			(processed[key] as string) = value.replace(/{host}/g, host);
		}
	}
	return processed;
}

/** No parameters: one array for every render, so the examples are not rebuilt. */
const NO_PARAMS: ICallExampleParam[] = [];

// =============================================================================
// Component
// =============================================================================

export default function EndpointInfoModal({ endpointInfo, isOpen, onClose, onOpenLink, tool, onOpenTool, displayName, host, onCreateEndpointKey, params, lanes }: IEndpointInfoModalProps): ReactElement | null {
	// The key minted for THIS endpoint, shown once (plan §2.4): never stored,
	// dropped when the modal shows another endpoint.
	const [minted, setMinted] = useState<IMintedEndpointKey | null>(null);
	const [minting, setMinting] = useState(false);
	const [mintError, setMintError] = useState<string | null>(null);
	// Bumped per mint and per endpoint change; a mint whose generation is no
	// longer current belongs to a previous endpoint and is ignored.
	const mintGenerationRef = React.useRef(0);
	const [copyFeedback, setCopyFeedback] = useState<string | null>(null);
	const onCloseRef = React.useRef(onClose);
	onCloseRef.current = onClose;

	// Drop the minted key when the panel is showing a different endpoint.
	const endpointKey = endpointInfo?.['url-link'] ?? endpointInfo?.address ?? null;
	React.useEffect(() => {
		setMinted(null);
		setMintError(null);
		setMinting(false);
		mintGenerationRef.current++;
	}, [endpointKey]);

	if (!endpointInfo || !isOpen) return null;

	const processed = processEndpointInfo(endpointInfo, host);
	// A chat/dropper source has no URL (its page servers are gone): the modal
	// then shows the address and the Open button, no door and no examples.
	const endpointUrl = processed['url-link'] ?? '';
	const address = processed.address;
	const isLocalEndpoint = /localhost|127\.0\.0\.1|0\.0\.0\.0/i.test(endpointUrl);
	const isWebhookEndpoint = /web[\s-]?hook/i.test(endpointUrl) || /web[\s-]?hook/i.test(processed['url-text'] ?? '');
	// The lanes the examples' HTTP body is derived from: the source's declared
	// lanes narrowed by what a component reads from it, here the running
	// endpoint's own note when it carries one; unknown when neither is known
	const exampleLanes = lanes || endpointInfo.lanes ? acceptedLanes(lanes, endpointInfo.lanes) : undefined;

	// An open-source server makes no keys: the modal says which key callers send instead
	const noAccountKeys = serverHasNoAccountKeys(currentAccountOf(ConnectionManager.getInstance()));

	/** Create API key: task.data on this address, frozen to the home team, shown once.
	 *  A mint is tied to the endpoint it started for: the modal stays mounted
	 *  between endpoints, so a result that lands after the endpoint changed is
	 *  dropped rather than shown as the new endpoint's key. */
	const handleMint = async (): Promise<void> => {
		if (!onCreateEndpointKey || !address) return;
		const mine = ++mintGenerationRef.current;
		setMinting(true);
		setMintError(null);
		try {
			const result = await onCreateEndpointKey(address);
			if (mine !== mintGenerationRef.current) return;
			setMinted(result);
		} catch (e) {
			if (mine !== mintGenerationRef.current) return;
			setMintError(e instanceof Error ? e.message : String(e));
		} finally {
			if (mine === mintGenerationRef.current) setMinting(false);
		}
	};
	const handleCopy = (text: string, label: string) => {
		navigator.clipboard
			.writeText(text)
			.then(() => {
				setCopyFeedback(label);
				setTimeout(() => setCopyFeedback(null), 1500);
			})
			.catch(() => {
				// Clipboard not available
			});
	};

	const iconBtn = (label: string): React.CSSProperties => ({
		...styles.iconBtn,
		...(copyFeedback === label ? styles.iconBtnSuccess : {}),
	});

	// A chat / dropper source is used through its signed-in app: the node's
	// own button opens it beside the canvas, and a link that names the pipe
	// (?appid=…&pipe=<address>) opens it in the browser (plan §3.6). No
	// credential rides a URL (plan §2.4).
	const envHintText = isWebhookEndpoint ? (isLocalEndpoint ? 'This endpoint points to a local host. Use a public tunnel/domain before integrating external webhook providers.' : 'This endpoint uses a non-local host and can be used for external webhook integrations.') : 'This source has no URL. Open it in its app beside the canvas, or share a link that names the pipe (?appid=<app>&pipe=<address>); sign-in happens in the app, so no key rides a URL. The SDK reaches it by address.';

	return createPortal(
		/* Backdrop is inert: dismissal is deliberate-only (close button) per the
		   2026-07-08 design decision — clicking outside must NOT close. */
		<div style={styles.overlay}>
			<div style={styles.modal}>
				{/* Header */}
				<div style={styles.header}>
					{/* The display name; the address is the Address row's, below */}
					<div style={styles.title}>{displayName ? `Endpoint — ${displayName}` : address ? `Endpoint — ${address}` : 'Endpoint'}</div>
					<button style={styles.closeBtn} onClick={() => onCloseRef.current()}>
						×
					</button>
				</div>

				{/* Body */}
				<div style={styles.body}>
					{/* URL Section — the data door of a webhook */}
					{endpointUrl ? (
						<div style={styles.configItem}>
							<div style={styles.envRow}>
								<span style={styles.envLabel}>Environment</span>
								<span style={isLocalEndpoint ? styles.envBadgeLocal : styles.envBadgeProd}>{isLocalEndpoint ? 'Local' : 'Production'}</span>
							</div>
							<div style={styles.envHint}>{envHintText}</div>
							<div style={styles.configLabel}>{processed['url-text']}</div>
							<div style={styles.configValueRow}>
								<div style={styles.configValueLink}>
									<a
										href="#"
										style={styles.link}
										onClick={(e) => {
											e.preventDefault();
											onOpenLink?.(endpointUrl, displayName);
										}}
									>
										{endpointUrl}
									</a>
								</div>
								<button style={iconBtn('url')} onClick={() => handleCopy(endpointUrl, 'url')}>
									{copyFeedback === 'url' ? 'Copied!' : 'Copy'}
								</button>
							</div>
						</div>
					) : (
						/* A front end without a door: the node's Open button, beside the address below */
						<div style={styles.configItem}>
							<div style={styles.envHint}>{envHintText}</div>
							{tool && onOpenTool && (
								<div style={styles.configValueRow}>
									<Button small variant="primary" onClick={() => onOpenTool(tool.appId, tool.address, tool.nodeId)}>
										{tool.label}
									</Button>
								</div>
							)}
						</div>
					)}

					{/* Address — what a caller POSTs to and what a key is scoped to (plan §2.2) */}
					{address && (
						<div style={styles.configItem}>
							<div style={styles.configLabel}>Address</div>
							<div style={styles.configValueRow}>
								<div style={styles.configValue}>{address}</div>
								<button style={iconBtn('address')} onClick={() => handleCopy(address, 'address')}>
									{copyFeedback === 'address' ? 'Copied!' : 'Copy'}
								</button>
							</div>
						</div>
					)}

					{/* Key for this endpoint — the modal MINTS it (plan §2.4, mockup 3.5):
					    task.data, this one address, the home team, shown once; it is
					    listed and revoked in Settings › Account › API Keys. */}
					{isWebhookEndpoint && address && (
						<div style={styles.configItem}>
							<div style={styles.configLabel}>Key for this endpoint</div>
							<div style={styles.envHint}>External systems POST to this address with an account key in the Authorization header; ?auth= is not accepted. {noAccountKeys ? 'This server has one API key (RR_APIKEY) and cannot create a key for a single endpoint. Callers send that key, which gives full access to the server, so share it only with systems you trust. A local server started without RR_APIKEY has no key: callers still send the header, with any value but an empty one.' : `Create API key mints a key scoped to task.data on ${address}, frozen to your home team, with no expiry. Nothing broader.`}</div>
							{noAccountKeys ? null : minted ? (
								<>
									<div style={styles.configValueRow}>
										<div style={styles.configValue}>{minted.key}</div>
										<button style={iconBtn('mintedKey')} onClick={() => handleCopy(minted.key, 'mintedKey')}>
											{copyFeedback === 'mintedKey' ? 'Copied!' : 'Copy'}
										</button>
									</div>
									<div style={styles.securityNote}>
										<strong>Shown once:</strong> copy it now. It is listed in Settings › Account › API Keys as &quot;{minted.name}&quot;{minted.teamId ? ' with its frozen team' : ''}; revoke it there. The examples below carry it.
									</div>
								</>
							) : (
								<div style={styles.configValueRow}>
									{onCreateEndpointKey ? (
										<button style={styles.iconBtn} disabled={minting} onClick={() => void handleMint()}>
											{minting ? 'Creating…' : 'Create API key'}
										</button>
									) : (
										<div style={styles.envHint}>This host cannot mint keys; create one in Settings › Account › API Keys with this address as its endpoint.</div>
									)}
								</div>
							)}
							{mintError && <div style={styles.securityNote}>Could not create the key: {mintError}</div>}
						</div>
					)}

					{/* How the source is called: the block the API Params page shows, for
					    this address, with the pipeline's parameters and the key just
					    minted (a placeholder before). */}
					{address && <CallExamples address={address} params={params ?? NO_PARAMS} host={host} apiKey={minted?.key} {...(exampleLanes ? { lanes: exampleLanes } : {})} />}
				</div>
			</div>
		</div>,
		document.body
	);
}
