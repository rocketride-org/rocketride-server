// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ConnectionConfig — shared connection mode selector + panel.
 *
 * Renders the connection mode dropdown and the appropriate panel for the
 * selected mode. Used by both the Welcome page and the Settings page.
 *
 * The `simplified` prop is passed through to each panel so they can hide
 * advanced fields when used in a welcome/onboarding context.
 */

import React from 'react';
import { LocalPanel } from './panels/LocalPanel';
import { CloudPanel } from './panels/CloudPanel';
import { RefusedCredentialNotice } from './panels/RefusedCredentialNotice';
import { OnPremPanel } from './panels/OnPremPanel';
import { DockerPanel } from './panels/DockerPanel';
import { ServicePanel } from './panels/ServicePanel';
import { settingsStyles as S } from '../settings/SettingsWebview';
import type { SettingsData, ConnectionMode, EngineVersionItem, MessageData } from '../settings/SettingsWebview';
import type { ServiceStatus, DockerStatus, VersionOption } from './panels/shared';

// =============================================================================
// TYPES
// =============================================================================

export interface ConnectionConfigProps {
	simplified: boolean;
	idPrefix: string;

	/** Which connection group this config manages */
	group: 'development' | 'deployment';

	/**
	 * The other group's connection mode (dev's mode when rendering deploy,
	 * deploy's mode when rendering dev). Used to filter out incompatible
	 * mode combinations (service + docker port conflict).
	 */
	otherGroupMode?: ConnectionMode | null;

	// Mode change handler
	onConnectionModeChange: (mode: ConnectionMode) => void;

	// Settings + change handler
	settings: SettingsData;
	onSettingsChange: (settings: Partial<SettingsData>) => void;

	// Cloud
	cloudSignedIn: boolean;
	/** The server the session's token was minted against (subscribe gate). */
	cloudSignedInUrl?: string;
	/** Last sign-in attempt was waitlisted — CloudPanel shows the queue banner. */
	cloudWaitlisted?: boolean;
	cloudWaitlistedName?: string;
	cloudUserName: string;
	onCloudSignIn: () => void;
	onCloudSignOut: () => void;
	/** Staged (uncommitted) auth change — rendered by CloudPanel as a pending row. */
	cloudPending?: { signIn: boolean; signOut: boolean; userName: string; url: string };
	/** Discard the staged auth change (the pending row's Undo). */
	onCloudUndoPending?: () => void;
	onProbeCloudServer?: (cloudUrl: string) => void;
	isSaas?: boolean;
	/** The probe could not reach the server (transport failure). */
	probeUnreachable?: boolean;
	/** The server refused the credential this connection presented (the saved
	 * sign-in, the API key, or the key its mode connects with). */
	credentialRefused?: boolean;
	/** Whether the user has an active subscription. */
	isSubscribed?: boolean;
	/** Checkout callbacks for CloudPanel's embedded CheckoutModal. */
	onFetchPlans?: () => Promise<any[]>;
	onCreateCheckout?: (priceId: string) => Promise<{ clientSecret: string; subscriptionId: string }>;
	onConfirmPending?: (subscriptionId: string, priceId: string) => Promise<void>;
	onCheckoutSuccess?: () => void;

	// On-prem
	onClearCredentials: () => void;

	// Test connection (via ioControl) — all modes use the same callback
	onTestConnection: (mode: string, params?: Record<string, unknown>) => void;
	testMessage: MessageData | null;

	// Local engine
	engineVersions: EngineVersionItem[];
	engineVersionsLoading: boolean;

	// Docker
	dockerStatus: DockerStatus;
	dockerProgress: string | null;
	dockerError: string | null;
	dockerBusy: boolean;
	dockerAction: 'install' | 'update' | 'remove' | 'start' | 'stop' | null;
	dockerVersions: VersionOption[];
	dockerSelectedVersion: string;
	onDockerVersionChange: (v: string) => void;
	onDockerInstall: () => void;
	onDockerUpdate: () => void;
	onDockerRemove: () => void;
	onDockerStart: () => void;
	onDockerStop: () => void;

	// Service
	serviceStatus: ServiceStatus;
	serviceProgress: string | null;
	serviceError: string | null;
	serviceBusy: boolean;
	serviceAction: 'install' | 'update' | 'remove' | 'start' | 'stop' | null;
	serviceVersions: VersionOption[];
	serviceSelectedVersion: string;
	onServiceVersionChange: (v: string) => void;
	onServiceInstall: () => void;
	onServiceUpdate: () => void;
	onServiceRemove: () => void;
	onServiceStart: () => void;
	onServiceStop: () => void;
	/** Sudo entry (Linux/macOS service lifecycle) — shown when
	 *  host.engine.control answers needsSudo. */
	sudoPromptVisible: boolean;
	sudoPasswordInput: string;
	onSudoPasswordChange: (pw: string) => void;
	onSudoSubmit: () => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

export const ConnectionConfig: React.FC<ConnectionConfigProps> = (props) => {
	const { simplified, idPrefix, group, onConnectionModeChange, settings, onSettingsChange, cloudSignedIn, cloudUserName, onCloudSignIn, onCloudSignOut, onClearCredentials, onTestConnection, testMessage, engineVersions, engineVersionsLoading } = props;

	const groupSettings = settings[group];
	const connectionMode = groupSettings.connectionMode;

	/** Wrap a partial group update in the correct nested key */
	const changeGroup = (partial: Record<string, unknown>): void => {
		onSettingsChange({ [group]: partial } as Partial<SettingsData>);
	};

	const handleModeChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
		onConnectionModeChange(e.target.value as ConnectionMode);
	};


	/**
	 * Determines which mode options to show in the dropdown.
	 *
	 * Filtering rules (applied to both dev and deploy groups):
	 *   - Service + Docker → incompatible (port conflict on 5565)
	 *   - Cloud + Cloud → shared OAuth token, only one can use cloud
	 *
	 * Additionally, for the deploy group only:
	 *   - Same mode as dev → hidden (it's implicitly shared)
	 */
	const getModeOptions = (): Array<{ value: string; label: string }> => {
		const allModes = [
			{ value: 'cloud', label: 'RocketRide Cloud' },
			{ value: 'docker', label: 'Docker' },
			{ value: 'service', label: 'Service' },
			{ value: 'onprem', label: 'Direct Connect' },
			{ value: 'local', label: 'Local' },
		];

		const otherMode = props.otherGroupMode;

		return allModes.filter(({ value }) => {
			if (!otherMode) return true;

			// Service + Docker conflict on port 5565 (both directions)
			if (value === 'service' && otherMode === 'docker') return false;
			if (value === 'docker' && otherMode === 'service') return false;

			// Cloud uses shared OAuth token — can't have both independently
			if (value === 'cloud' && otherMode === 'cloud') return false;

			// Deploy only: same mode as dev is implicit sharing, hide it
			if (group === 'deployment' && value === otherMode) return false;

			return true;
		});
	};

	const modeOptions = getModeOptions();

	// True when the current mode was filtered out by getModeOptions()
	// (e.g. user had 'docker' selected, then the other group switched to 'service').
	// Forces the dropdown to show a "Select a mode..." placeholder.
	const modeConflict = connectionMode
		? !modeOptions.some((opt) => opt.value === connectionMode)
		: false;

	return (
		<>
			{/* Connection mode dropdown */}
			<div style={S.formGroup}>
				<label htmlFor={`${idPrefix}-connectionMode`} style={S.label}>
					Connection mode
				</label>
				<select id={`${idPrefix}-connectionMode`} value={modeConflict ? '' : (connectionMode ?? '')} onChange={handleModeChange}>
					{(modeConflict || !connectionMode) && <option value="" disabled>Select a mode...</option>}
					{modeOptions.map((opt) => (
						<option key={opt.value} value={opt.value}>{opt.label}</option>
					))}
				</select>
				{modeConflict ? (
					<div style={{ ...S.helpText, color: 'var(--vscode-editorWarning-foreground)' }}>
						The previous mode is no longer available. Please select a different mode.
					</div>
				) : (
					<div style={S.helpText}>Choose where your server runs for development and deployment</div>
				)}
			</div>

			{/* Mode-specific panel — hidden when no mode selected or mode has a conflict */}
			{connectionMode && !modeConflict && <div style={{ ...S.modeConfigBox, marginTop: 8 }}>
				{/* A refused credential, in the modes whose panel has no state of
				    its own for it (the cloud panel draws the same notice with
				    its sign-in actions). */}
				{props.credentialRefused && connectionMode !== 'cloud' && <RefusedCredentialNotice facts={{ mode: connectionMode }} />}

				{connectionMode === 'cloud' && <CloudPanel idPrefix={idPrefix} cloudSignedIn={cloudSignedIn} cloudUserName={cloudUserName} cloudSignedInUrl={props.cloudSignedInUrl} waitlisted={props.cloudWaitlisted} waitlistedName={props.cloudWaitlistedName} onCloudSignIn={onCloudSignIn} onCloudSignOut={onCloudSignOut} pending={props.cloudPending} onUndoPending={props.onCloudUndoPending} simplified={simplified} useCustomServer={groupSettings.useCustomServer} customUrl={groupSettings.cloudUrl} defaultCloudUrl={groupSettings.defaultCloudUrl} onUseCustomServerChange={(v) => changeGroup({ useCustomServer: v })} onCustomUrlChange={(url) => changeGroup({ cloudUrl: url })} isSaas={props.isSaas} probeUnreachable={props.probeUnreachable} sessionRejected={props.credentialRefused} onProbeServer={props.onProbeCloudServer} isSubscribed={props.isSubscribed} onFetchPlans={props.onFetchPlans} onCreateCheckout={props.onCreateCheckout} onConfirmPending={props.onConfirmPending} onCheckoutSuccess={props.onCheckoutSuccess} />}

				{connectionMode === 'onprem' && <OnPremPanel idPrefix={idPrefix} hostUrl={groupSettings.hostUrl} onHostUrlChange={(url) => changeGroup({ hostUrl: url })} apiKey={groupSettings.apiKey} onApiKeyChange={(key) => changeGroup({ apiKey: key, hasApiKey: key.trim().length > 0 })} onClearApiKey={onClearCredentials} onTestConnection={(hostUrl, apiKey) => onTestConnection('onprem', { hostUrl, apiKey })} testMessage={testMessage} />}

				{connectionMode === 'local' && <LocalPanel idPrefix={idPrefix} engineVersion={groupSettings.local.engineVersion} onVersionChange={(v) => changeGroup({ local: { engineVersion: v } })} engineVersions={engineVersions} engineVersionsLoading={engineVersionsLoading} simplified={simplified} />}

				{connectionMode === 'docker' && <DockerPanel idPrefix={idPrefix} status={props.dockerStatus} progress={props.dockerProgress} error={props.dockerError} busy={props.dockerBusy} action={props.dockerAction} versions={props.dockerVersions} selectedVersion={props.dockerSelectedVersion} onVersionChange={props.onDockerVersionChange} onInstall={props.onDockerInstall} onUpdate={props.onDockerUpdate} onRemove={props.onDockerRemove} onStart={props.onDockerStart} onStop={props.onDockerStop} onTestConnection={() => onTestConnection('docker')} testMessage={testMessage} simplified={simplified} />}

				{connectionMode === 'service' && <ServicePanel idPrefix={idPrefix} status={props.serviceStatus} progress={props.serviceProgress} error={props.serviceError} busy={props.serviceBusy} action={props.serviceAction} versions={props.serviceVersions} selectedVersion={props.serviceSelectedVersion} onVersionChange={props.onServiceVersionChange} onInstall={props.onServiceInstall} onUpdate={props.onServiceUpdate} onRemove={props.onServiceRemove} onStart={props.onServiceStart} onStop={props.onServiceStop} sudoPromptVisible={props.sudoPromptVisible} sudoPasswordInput={props.sudoPasswordInput} onSudoPasswordChange={props.onSudoPasswordChange} onSudoSubmit={props.onSudoSubmit} onTestConnection={() => onTestConnection('service')} testMessage={testMessage} simplified={simplified} />}
			</div>}
		</>
	);
};
