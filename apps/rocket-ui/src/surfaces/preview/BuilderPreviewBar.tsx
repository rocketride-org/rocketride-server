// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The bar over the running app on Builder's stage: its name, what the build is doing, desktop or phone,
 * refresh, Publish and close. It stands in for the App Builder's toolbar and console there, so a failed
 * build shows its reason here.
 */

import React, { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Monitor, RefreshCw, Smartphone, X } from 'lucide-react';
import { Banner, Button, commonStyles } from 'shell';
import type { IAppBuilderHost, WatchStatus } from 'shared/tools/appdev';
import { ExpandButton, StageTabs, useStageHasChat } from '../mode/builderStage';
import { chatAbout } from '../start/chatAbout';
import { BUILD_FAILED } from './firstBuild';

/** The two frames Builder offers. */
export type PreviewFrame = 'fill' | 'phone';

const styles: Record<string, CSSProperties> = {
	bar: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		height: 40,
		flexShrink: 0,
		padding: '0 8px 0 14px',
		background: 'var(--rr-bg-card)',
		borderBottom: '1px solid var(--rr-border)',
	},
	name: { ...commonStyles.textEllipsis, flex: '0 1 auto', minWidth: 0, fontSize: 13, fontWeight: 600, color: 'var(--rr-text-primary)' },
	// never shortened: a long app name gives way to it
	status: { flexShrink: 0, marginLeft: 6, marginRight: 'auto', whiteSpace: 'nowrap', fontSize: 12, color: 'var(--rr-text-secondary)' },
	publish: { marginLeft: 4 },
	error: { flexShrink: 0, maxHeight: 120, overflowY: 'auto', padding: 8, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' },
};

/** What the bar says while a build runs; nothing once the app is up. */
const STATUS_TEXT: Partial<Record<WatchStatus['state'], string>> = { installing: 'Installing…', building: 'Building…', held: 'Waiting for your approval' };

export interface BuilderPreviewBarProps {
	host: IAppBuilderHost;
	name: string;
	frame: PreviewFrame;
	onFrame: (frame: PreviewFrame) => void;
	/** The first version is not up yet: its cover says how it goes, and there is nothing to size, refresh or publish. */
	firstBuild: boolean;
	/** The files hold changes the app on screen does not run yet. */
	unbuilt: boolean;
	/** The bar's banner tells a failed build (failureShownBy); false while the preview's own cover tells it. */
	tellsFailure: boolean;
	/** The publish screen is over the app. */
	publishing: boolean;
	onPublishing: (open: boolean) => void;
	/** Closes the app. */
	onClose: () => void;
}

export const BuilderPreviewBar: React.FC<BuilderPreviewBarProps> = ({ host, name, frame, onFrame, firstBuild, unbuilt, tellsFailure, publishing, onPublishing, onClose }) => {
	const [watch, setWatch] = useState<WatchStatus | null>(null);
	useEffect(() => host.subscribeWatch?.(setWatch), [host]);
	const hasChat = useStageHasChat();
	// publishing packs the files as they are now, which until the build is up are not what the person sees
	const pending = unbuilt || watch?.state === 'held';
	const notShown = pending || (!!watch && watch.state !== 'ok' && watch.state !== 'idle');

	return (
		<>
			<div style={styles.bar}>
				<StageTabs title={name} titleStyle={styles.name} />
				<span role="status" style={styles.status}>
					{watch && !firstBuild && STATUS_TEXT[watch.state]}
				</span>
				{/* it stands where Publish was: the second click of a double click is not for it */}
				{publishing ? (
					<Button variant="ghost" small onClick={(e) => e.detail < 2 && onPublishing(false)}>
						Back to the app
					</Button>
				) : firstBuild ? null : (
					<>
						<Button variant={frame === 'fill' ? 'secondary' : 'ghost'} small title="Desktop" ariaLabel="Desktop" pressed={frame === 'fill'} onClick={() => onFrame('fill')}>
							<Monitor size={14} />
						</Button>
						<Button variant={frame === 'phone' ? 'secondary' : 'ghost'} small title="Phone" ariaLabel="Phone" pressed={frame === 'phone'} onClick={() => onFrame('phone')}>
							<Smartphone size={14} />
						</Button>
						{/* a reload also approves the changes that wait, so while some do, the one button says so */}
						{host.reloadPreview && pending && (
							<Button variant="secondary" small title="Approve Rocket's latest changes and run them in the app" onClick={() => host.reloadPreview?.()}>
								Run changes
							</Button>
						)}
						{host.reloadPreview && !pending && (
							<Button variant="ghost" small title="Refresh the app" ariaLabel="Refresh the app" onClick={() => host.reloadPreview?.()}>
								<RefreshCw size={14} />
							</Button>
						)}
						<span style={styles.publish}>
							<Button variant="primary" small disabled={notShown} title={pending ? 'Run the latest changes first' : notShown ? 'Publish once the app is running' : undefined} onClick={() => onPublishing(true)}>
								Publish
							</Button>
						</span>
					</>
				)}
				{hasChat && <ExpandButton />}
				{!hasChat && !firstBuild && (
					<Button variant="secondary" small onClick={() => chatAbout(name)}>
						Start a chat
					</Button>
				)}
				<Button variant="ghost" small title="Close" ariaLabel="Close" onClick={onClose}>
					<X size={14} />
				</Button>
			</div>
			{watch?.state === 'error' && tellsFailure && !publishing && (
				<div style={styles.error}>
					<Banner variant="error">{BUILD_FAILED} {watch.reason}</Banner>
				</div>
			)}
		</>
	);
};
