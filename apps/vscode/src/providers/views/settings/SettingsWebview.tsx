// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * SettingsWebview — the Settings framework page as a shell bus realm.
 *
 * Configuration dashboard for the extension: connection settings with
 * cloud/local mode support, pipeline defaults, engine lifecycle, and
 * integrations. Everything the page needs from the host rides the bus:
 * settings via `host.settings.*`, staged cloud auth via `host.cloud.*`,
 * engine installs/status via `host.engine.*`, the server probe via
 * `host.server.probe`, a connection's sign-in in the system browser via
 * `host.settings.oauthStart` (its return comes back on the retained
 * `settings:signIn` topic and goes to the shell's sign-in), and checkout via
 * the brokered `client.billing.*` ops. Results answer each call directly —
 * there is no message switch, no resolver table, and no echo-routing.
 *
 * NOTE (scope): the VS Code and cloud settings surfaces are intentionally
 * different UIs today — unifying them is a later sprint. This page migrated
 * MECHANICS only.
 */

import React, { useState, useEffect, useRef, useMemo, useCallback, CSSProperties } from 'react';
import { ConnectionManager, SettingsPage, buildSettingsRegistry, registerSettings, getSettingsContributions, onSettingsContributionsChanged, AccountProvider, CheckoutFlow, createMirroredPrefsStore, useGridConfigAnswering, OAuthEnvProvider, OAUTH_ROOT_URL, deliverSignInReturn } from 'shell';
import type { SettingsRichSection, ISettingsRichContext, AppManifestEntry, IOAuthEnv } from 'shell';
import { SHELL_PARTITION } from 'shell';
import { CheckoutUnavailableNotice } from '../components/CheckoutUnavailableNotice';
import type { StripeKeyReason } from 'shared/ops/hostOps';
import type { ConnectResult } from 'rocketride';
import { ConnectionSettings } from './ConnectionSettings';
import { DeploySettings } from './DeploySettings';
import { MessageDisplay } from './MessageDisplay';
import { commonStyles } from 'shell';
import type { CheckoutPlan } from 'shell';
import type { ServiceStatus, DockerStatus, VersionOption } from '../components/panels/shared';
import { PLATFORM_APP_ID } from '../../../shared/types';
import { TOOL_SETTINGS_CONTRIBUTIONS } from 'shared/tools/toolSettingsContributions';
import { INTEGRATIONS_SETTINGS, INTEGRATIONS_APP_ID } from '../../../shared/integrationsSettings';
import { useMirroredWorkspaceSettings } from './settingsMirror';
import { handSignInReturns } from '../../../shared/util/settingsSignIn';
import { refusalDescribesDraft } from '../../../shared/util/connectionModeAuth';
import { LatestOnly } from '../../../shared/util/latestOnly';
import type { SettingsData as SharedSettingsData, SettingsConnectionMode, SettingsPayload, SettingsOpenArgs, CloudAuthStatus, EngineVersionItem as SharedEngineVersionItem, EngineVersionsPayload, EngineStatusPayload, EngineControlResult, EngineProgress, ServerProbeResult } from 'shared/ops/settingsOps';

import 'shell/themes/rocketride-default.css';
import '../../../themes/rocketride-vscode.css';
import '../../styles/root.css';

// ============================================================================
// TYPE DEFINITIONS
// ============================================================================
// The form's wire shapes are declared with the ops (shared/ops/settingsOps);
// they are re-exported here under their established names because the whole
// panel tree (ConnectionConfig, CloudPanel, ...) imports them from this
// module.

/** Available connection modes for dev/deploy targets. */
export type ConnectionMode = SettingsConnectionMode;

/** Root settings object persisted by the extension (the ops wire shape). */
export type SettingsData = SharedSettingsData;

/** A version entry returned from the GitHub releases API. */
export type EngineVersionItem = SharedEngineVersionItem;

// ============================================================================
// SETTINGS CONTRIBUTIONS — this realm's registered sections
// ============================================================================
// The settings realm registers what IT serves, like every realm: the builtin
// tools' sections ride the shared leaf (the SAME rows the cloud derives from
// the manifests — same ids, same Rocket Builder group, same product storage
// partition), and the Integrations section is the VS Code host's own block
// (workspace-scoped; deltas in `rocketride.vscode.workspace.json` — the
// extension's one app partition). Module
// scope, never unregistered — builtins' machinery is resident for the host's
// lifetime.
// NOTE: pinned STORE tools do not contribute here yet — their manifests live
// in other realms; a cross-realm contribution feed is a follow-up.
for (const contribution of TOOL_SETTINGS_CONTRIBUTIONS) registerSettings(contribution);
registerSettings({
	appId: INTEGRATIONS_APP_ID,
	name: 'Integrations',
	shells: ['vscode'],
	// Nav order (product rule): Account 10,
	// Agent Connections 25 (built into the shell's Settings),
	// Integrations 30, Connections 40, every other category 100.
	order: 30,
	configuration: INTEGRATIONS_SETTINGS,
});

/** Rich-section nav group: the two connection pages fold under one parent. */
const CONNECTIONS_GROUP = { id: 'connections', label: 'Connections' };

/** The Account group's nav identity (Profile / Billing / API Keys children). */
const ACCOUNT_GROUP = { id: 'account', label: 'Account' };

/** The one subscribable app this host offers: the platform app, which sells
 *  RocketRide's plans and token packs (its manifest's name and description). */
const PLATFORM_APP = {
	id: PLATFORM_APP_ID,
	name: 'RocketRide',
	description: "RocketRide's plans and token packs.",
};

/** Legacy open-args focus ids → the new nav section ids. */
const FOCUS_TO_SECTION: Record<string, string> = {
	development: 'host:development',
	deployment: 'host:deployment',
	pipeline: 'builtin.pipelines',
	integrations: INTEGRATIONS_APP_ID,
	account: 'account:profile',
	'account:profile': 'account:profile',
	'account:billing': 'account:billing',
	'account:keys': 'account:keys',
};

/** Message displayed in the status banner (inline or global). */
export interface MessageData {
	level: 'success' | 'error' | 'info' | 'warning';
	message: string;
}

// ============================================================================
// SHARED STYLES — reused by ConnectionSettings, DeploySettings, and panels
// ============================================================================

export const settingsStyles = {
	// Card structure (from commonStyles)
	card: {
		...commonStyles.card,
		overflow: 'visible', // Allow child dropdowns (e.g., version picker) to extend beyond the card
	} as CSSProperties,
	cardHeader: commonStyles.cardHeader as CSSProperties,
	cardBody: {
		...commonStyles.cardBody,
		display: 'flex',
		flexDirection: 'column',
		gap: 16,
	} as CSSProperties,
	sectionDescription: {
		...commonStyles.textMuted,
		fontSize: 13,
		margin: 0,
	} as CSSProperties,
	formGrid: {
		display: 'grid',
		gap: 16,
		gridTemplateColumns: '1fr',
	} as CSSProperties,
	formGroup: {
		display: 'flex',
		flexDirection: 'column',
	} as CSSProperties,
	label: {
		fontWeight: 600,
		marginBottom: 6,
		fontSize: 13,
	} as CSSProperties,
	helpText: {
		...commonStyles.textMuted,
		marginTop: 4,
		lineHeight: 1.4,
	} as CSSProperties,
	modeConfigBox: {
		...commonStyles.cardFlat,
		gridColumn: '1 / -1',
		display: 'flex',
		flexDirection: 'column',
		gap: 16,
		overflow: 'visible', // Allow version dropdown to extend beyond the card boundary
	} as CSSProperties,
	modeConfigDesc: {
		...commonStyles.textMuted,
		fontSize: 11.5,
		lineHeight: 1.5,
		margin: 0,
	} as CSSProperties,
	checkboxGroup: {
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
	} as CSSProperties,
	checkboxLabel: {
		display: 'flex',
		alignItems: 'center',
		cursor: 'pointer',
		fontWeight: 'normal',
		margin: 0,
	} as CSSProperties,
	checkboxInput: {
		margin: '0 8px 0 0',
		flexShrink: 0,
		cursor: 'pointer',
	} as CSSProperties,
	checkboxSpan: {
		fontWeight: 600,
		fontSize: 13,
	} as CSSProperties,
	checkboxHelpText: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		marginLeft: 24,
		marginTop: 2,
		marginBottom: 8,
		lineHeight: 1.4,
	} as CSSProperties,
	// Flat page column — stacks description and controls with a uniform
	// gap (the page names the section above it).
	pageBody: {
		display: 'flex',
		flexDirection: 'column',
		gap: 16,
	} as CSSProperties,
};

// ============================================================================
// FOOTER STYLES — Save/Cancel action row (mirrors DetailPanel's footer)
// ============================================================================

/**
 * Connection-pane action row: a top-divided, right-aligned Save & Reconnect /
 * Cancel pair, rendered at the end of each Connections rich section while the
 * connection blob has unsaved edits (rich sections own their footers — the
 * schema sections' Save/Cancel is SettingsPage's own).
 */
const settingsFooterStyles = {
	bar: {
		flex: 'none',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'flex-end',
		gap: 8,
		padding: '12px 0 0',
		marginTop: 16,
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,
	cancel: { ...commonStyles.buttonSecondary } as CSSProperties,
	save: { ...commonStyles.buttonPrimary } as CSSProperties,
};

// ============================================================================
// DEFAULT FORM STATE (pre-hydration)
// ============================================================================

const DEFAULT_SETTINGS: SettingsData = {
	development: {
		connectionMode: 'local',
		hostUrl: 'http://localhost:5565',
		useCustomServer: false,
		cloudUrl: '',
		defaultCloudUrl: '',
		hasApiKey: false,
		apiKey: '',
		local: { engineVersion: 'latest' },
	},
	deployment: {
		connectionMode: null,
		hostUrl: '',
		useCustomServer: false,
		cloudUrl: '',
		defaultCloudUrl: '',
		hasApiKey: false,
		apiKey: '',
		local: { engineVersion: 'latest' },
	},
};

// ============================================================================
// MAIN SETTINGS VIEW COMPONENT
// ============================================================================

/**
 * Settings — the extension's configuration dashboard, served by the
 * page-frame bundle as a socketless bus realm.
 */
export const Settings: React.FC = () => {
	const cm = ConnectionManager.getInstance();
	const req = useCallback(<T,>(op: string, params?: unknown): Promise<T> => cm.request(op, (params ?? {}) as never) as Promise<T>, [cm]);

	// ========================================================================
	// STATE MANAGEMENT
	// ========================================================================

	const [settings, setSettings] = useState<SettingsData>(DEFAULT_SETTINGS);
	const [message, setMessage] = useState<MessageData | null>(null);
	const [testMessage, setTestMessage] = useState<MessageData | null>(null);
	const [engineVersions, setEngineVersions] = useState<EngineVersionItem[]>([]);
	const [engineVersionsLoading, setEngineVersionsLoading] = useState(false);

	// Per-group cloud probe results. `isSaas` keeps its LAST value while a
	// re-probe is in flight so the auth UI doesn't flicker away on every
	// keystroke in the URL field; undefined = never probed ("Checking...").
	// Each probe answers its own request — a per-group sequence drops a stale
	// result that lands after a newer probe was issued.
	const [devProbe, setDevProbe] = useState<{ isSaas?: boolean; unreachable: boolean }>({ unreachable: false });
	const [deployProbe, setDeployProbe] = useState<{ isSaas?: boolean; unreachable: boolean }>({ unreachable: false });
	const probeSeqRef = useRef<{ development: number; deployment: number }>({ development: 0, deployment: 0 });
	// The address each group probed last, probed again when the connection changes
	const probedUrlRef = useRef<{ development: string; deployment: string }>({ development: '', deployment: '' });
	// Whether the server refused the credential each connection presents (the
	// host's cloud status): the saved sign-in, the API key, or the key its mode
	// connects with. Each connection's panel says so; a saved sign-in the
	// server no longer accepts is not shown as signed in.
	const [credentialRefused, setCredentialRefused] = useState<{ development: boolean; deployment: boolean }>({ development: false, deployment: false });

	// Cloud auth state
	const [cloudSignedIn, setCloudSignedIn] = useState(false);
	// Subscription state — defaults to false so the subscribe button shows until the host confirms
	const [subscribed, setSubscribed] = useState(false);
	const [cloudUserName, setCloudUserName] = useState('');
	// The server the session's token was minted against — CloudPanel's
	// subscribe gate compares the form's target against it.
	const [cloudSignedInUrl, setCloudSignedInUrl] = useState('');
	// Last sign-in attempt came back waitlisted (auth fine, access queued) —
	// CloudPanel renders the friendly access-queue banner.
	const [cloudWaitlisted, setCloudWaitlisted] = useState(false);
	const [cloudWaitlistedName, setCloudWaitlistedName] = useState('');
	// Staged (uncommitted) cloud auth change — sign-in/sign-out from the Cloud
	// panel applies only on Save, so it participates in dirty tracking.
	const [cloudPending, setCloudPending] = useState<{ signIn: boolean; signOut: boolean; userName: string; url: string }>({ signIn: false, signOut: false, userName: '', url: '' });

	// Docker state
	const [dockerStatus, setDockerStatus] = useState<DockerStatus>({ state: 'not-installed', version: null, publishedAt: null, imageTag: null });
	const [dockerProgress, setDockerProgress] = useState<string | null>(null);
	const [dockerError, setDockerError] = useState<string | null>(null);
	const [dockerBusy, setDockerBusy] = useState(false);
	const [dockerAction, setDockerAction] = useState<'install' | 'update' | 'remove' | 'start' | 'stop' | null>(null);
	const [dockerTags, setDockerTags] = useState<string[]>([]);
	const [dockerSelectedVersion, setDockerSelectedVersion] = useState('latest');

	// Service state
	const [serviceStatus, setServiceStatus] = useState<ServiceStatus>({ state: 'not-installed', version: null, publishedAt: null, installPath: null });
	const [serviceProgress, setServiceProgress] = useState<string | null>(null);
	const [serviceError, setServiceError] = useState<string | null>(null);
	const [serviceBusy, setServiceBusy] = useState(false);
	const [serviceAction, setServiceAction] = useState<'install' | 'update' | 'remove' | 'start' | 'stop' | null>(null);
	const [serviceSelectedVersion, setServiceSelectedVersion] = useState('latest');

	// A connection's sign-in (Settings › Agent Connections): the broker, the
	// host's return address, and the system browser; the return comes back on
	// the host's deep link (handSignInReturns below). Until the host says
	// where the broker returns, the sign-in renders disabled.
	const [oauthReturnUrl, setOauthReturnUrl] = useState('');
	const oauthEnv = useMemo<IOAuthEnv>(() => (oauthReturnUrl ? { oauth2RootUrl: OAUTH_ROOT_URL, oauthReturnUrl, onOpenExternal: (url: string) => cm.emitOp('host.settings.oauthStart', { url }) } : { oauth2RootUrl: '', oauthReturnUrl: '' }), [cm, oauthReturnUrl]);

	// Deep-link target — the nav section the page opens (or re-focuses) on.
	// SettingsPage follows changes live, so a re-fired open command retargets
	// the nav without a remount (an unsaved draft survives).
	const [initialSection, setInitialSection] = useState<string | undefined>(undefined);
	// A deep link is a request, not a state: SettingsPage follows a CHANGE of
	// the section, so once it has been handed over it is cleared. Left set, a
	// second request for the same section (Choose a plan again, after
	// navigating away from Billing) changed nothing and did nothing. This
	// effect runs after SettingsPage's own, which has followed the link by then.
	useEffect(() => {
		if (initialSection !== undefined) setInitialSection(undefined);
	}, [initialSection]);

	// ── Account group plumbing (the old Account page's host seams) ──────────
	// Mirrored prefs (SHELL partition) answer DataGrid layout persistence for
	// the billing dashboard and member grids, exactly as the old page did.
	const gridPrefs = useMemo(() => createMirroredPrefsStore(cm, SHELL_PARTITION), [cm]);
	useGridConfigAnswering(gridPrefs.store);
	useEffect(() => gridPrefs.dispose, [gridPrefs]);

	// The Stripe publishable key (host-probed; matches the CONNECTED server).
	// It is the connected server's, so it is asked for again whenever the
	// connection changes: a page opened while disconnected was told "no
	// connection" and kept saying checkout was unavailable after connecting,
	// and a switch of server kept the last server's key. `stripePending` is
	// true from a question until its answer; an answer a later question has
	// overtaken is dropped.
	const [stripe, setStripe] = useState<{ key: string | null; reason?: StripeKeyReason } | null>(null);
	const [stripePending, setStripePending] = useState(true);
	useEffect(() => {
		const latest = new LatestOnly();
		const probe = (): void => {
			const current = latest.begin();
			setStripePending(true);
			const answered = (answer: { key: string | null; reason?: StripeKeyReason }): void => {
				if (!current()) return;
				setStripe(answer);
				setStripePending(false);
			};
			void cm.request('host.stripeKey', {}).then(
				(r) => answered(r as { key: string | null; reason?: StripeKeyReason }),
				() => answered({ key: null, reason: 'probe-failed' })
			);
		};
		probe();
		const offs = [cm.on('shell:connected', probe), cm.on('shell:disconnected', probe)];
		return () => {
			latest.end();
			offs.forEach((off) => off());
		};
	}, [cm]);

	// Mirrored account info — gates the Account group (no account, no group).
	const [account, setAccount] = useState<ConnectResult | null>(() => (cm.getAccountInfo() as ConnectResult | undefined) ?? null);
	useEffect(() => cm.on('shell:accountUpdate', (data) => setAccount(data as ConnectResult)), [cm]);
	const checkoutOrgId = account?.organization?.id ?? '';

	// Subscribe entry point: hand off to CheckoutFlow, or explain why not.
	const [showUnavailable, setShowUnavailable] = useState(false);
	const handleAccountSubscribe = useCallback(() => {
		if (!stripe?.key) {
			setShowUnavailable(true);
			return;
		}
		cm.emit('shell:subscribe', { app: PLATFORM_APP } as never);
	}, [cm, stripe]);

	// The open command's 'subscribe' action (a locked tool's "Choose a plan"):
	// open the plan selector without a second click. It waits for the Stripe
	// key probe of the connection as it is now to answer, since before that
	// Subscribe cannot tell a server with billing from one without. It runs
	// once, and the host is told, so a page that loads later is not handed
	// the action again.
	const [subscribeRequested, setSubscribeRequested] = useState(false);
	useEffect(() => {
		if (!subscribeRequested || stripePending || stripe === null) return;
		setSubscribeRequested(false);
		cm.emitOp('host.settings.openActionDone', {});
		handleAccountSubscribe();
	}, [cm, subscribeRequested, stripePending, stripe, handleAccountSubscribe]);

	// Dirty-state tracking — the footer Save/Cancel appear only when the user has edited something
	const [dirty, setDirty] = useState(false);
	const savedSettingsRef = useRef<SettingsData | null>(null);

	// Busy flags cross the push handlers' closures — refs keep them current.
	const dockerBusyRef = useRef(dockerBusy);
	dockerBusyRef.current = dockerBusy;
	const serviceBusyRef = useRef(serviceBusy);
	serviceBusyRef.current = serviceBusy;

	// ========================================================================
	// BUS WIRING — initial pulls + push handlers
	// ========================================================================

	const fetchVersions = useCallback((): void => {
		setEngineVersionsLoading(true);
		req<EngineVersionsPayload>('host.engine.versions').then(
			(v) => {
				setEngineVersions(v.releases);
				setDockerTags(v.dockerTags);
				setEngineVersionsLoading(false);
			},
			() => setEngineVersionsLoading(false)
		);
	}, [req]);

	const applySettingsPayload = useCallback((payload: SettingsPayload): void => {
		setSettings(payload.settings);
		setOauthReturnUrl(payload.oauthReturnUrl);
		// Deep-clone for cancel/reset so future edits don't mutate the snapshot
		savedSettingsRef.current = JSON.parse(JSON.stringify(payload.settings));
		setDirty(false);
		setSubscribed(payload.isSubscribed);
	}, []);

	const applyCloudStatus = useCallback((status: CloudAuthStatus): void => {
		setCloudSignedIn(status.signedIn);
		setCloudUserName(status.userName || '');
		setCloudSignedInUrl(status.signedInUrl || '');
		setCloudWaitlisted(Boolean(status.waitlisted));
		setCloudWaitlistedName(status.waitlistedName || '');
		setCloudPending({ signIn: status.pendingSignIn, signOut: status.pendingSignOut, userName: status.pendingUserName || '', url: status.pendingUrl || '' });
		setCredentialRefused({ development: Boolean(status.rejected?.development), deployment: Boolean(status.rejected?.deployment) });
		// A staged auth change is an unsaved edit — surface the Save/Cancel
		// footer so the user can commit or revert it.
		if (status.pendingSignIn || status.pendingSignOut) setDirty(true);
	}, []);

	const applyOpenArgs = useCallback((args: SettingsOpenArgs): void => {
		// Focus ids are the LEGACY tab names (the open command's public
		// vocabulary — commands and the auth-failure flow still speak them);
		// they map onto the unified page's section ids.
		// Any other focus is a section id itself (a rich section's), taken as given.
		const focus = typeof args.focus === 'string' ? args.focus : undefined;
		const section = focus && Object.prototype.hasOwnProperty.call(FOCUS_TO_SECTION, focus) ? FOCUS_TO_SECTION[focus] : focus;
		if (section) setInitialSection(section);
		if (args.action === 'subscribe') setSubscribeRequested(true);
	}, []);

	useEffect(() => {
		// Initial hydration: settings, cloud auth, engine status, open args,
		// and the version catalogs (host-cached, so the eager fetch is cheap).
		req<SettingsPayload>('host.settings.get').then(applySettingsPayload, () => {});
		req<CloudAuthStatus>('host.cloud.status').then(applyCloudStatus, () => {});
		req<EngineStatusPayload>('host.engine.status').then((p) => {
			setServiceStatus(p.service as ServiceStatus);
			setDockerStatus(p.docker as DockerStatus);
		}, () => {});
		req<SettingsOpenArgs>('host.settings.getOpenArgs').then(applyOpenArgs, () => {});
		fetchVersions();

		// Pushes from the host.
		const offs = [
			// Settings were saved (by any surface) — refresh to authoritative state.
			cm.handle('host.settings.changed', (p) => applySettingsPayload(p as SettingsPayload)),
			// The open command fired again while this page is live.
			cm.handle('host.settings.openArgs', (p) => applyOpenArgs(p as SettingsOpenArgs)),
			// Any cloud auth change (stored or staged).
			cm.handle('host.cloud.statusChanged', (p) => applyCloudStatus(p as CloudAuthStatus)),
			// The host's 3s poll — external state changes (NSSM, Docker Desktop).
			cm.handle('host.engine.statusChanged', (p) => {
				const payload = p as EngineStatusPayload;
				setServiceStatus(payload.service as ServiceStatus);
				setDockerStatus(payload.docker as DockerStatus);
				if (!serviceBusyRef.current) setServiceProgress(null);
				if (!dockerBusyRef.current) setDockerProgress(null);
			}),
			// Streamed install/update progress (replaces any previous error).
			cm.handle('host.engine.progress', (p) => {
				const { mode, message: progressMsg } = p as EngineProgress;
				if (mode === 'service') {
					setServiceProgress(progressMsg);
					setServiceError(null);
				} else if (mode === 'docker') {
					setDockerProgress(progressMsg);
					setDockerError(null);
				}
			}),
			// A connection sign-in's return, from the host's deep link: to the sign-in waiting for it, once.
			handSignInReturns(cm, deliverSignInReturn),
		];
		return () => offs.forEach((off) => off());
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, []);

	// ========================================================================
	// EVENT HANDLERS
	// ========================================================================

	/**
	 * Save all settings. The host persists atomically, commits any staged
	 * cloud auth change, reconciles engines in the background, and broadcasts
	 * `host.settings.changed`; resolution is the success signal.
	 */
	const handleSaveSettings = (): void => {
		const snapshot = JSON.parse(JSON.stringify(settings)) as SettingsData;
		req<void>('host.settings.save', { settings: snapshot }).then(
			() => {
				savedSettingsRef.current = snapshot;
				setDirty(false);
				setMessage({ level: 'success', message: 'Settings saved successfully!' });
				setTimeout(() => setMessage(null), 5000);
			},
			(error: unknown) => setMessage({ level: 'error', message: `Failed to save settings: ${error instanceof Error ? error.message : String(error)}` })
		);
	};

	/** Revert to last-saved settings and clear dirty state — including any
	 *  staged cloud sign-in/sign-out held on the host side. */
	const handleCancelSettings = useCallback((): void => {
		if (savedSettingsRef.current) {
			setSettings(JSON.parse(JSON.stringify(savedSettingsRef.current)));
		}
		cm.emitOp('host.cloud.clearPending', {});
		setDirty(false);
	}, [cm]);

	/**
	 * Test connection via host.engine.control. On-prem passes hostUrl/apiKey
	 * as params; service/docker use their known defaults on the backend. The
	 * result answers this call directly.
	 */
	const handleTestConnection = (mode: string, params?: Record<string, unknown>): void => {
		setTestMessage(null);
		req<EngineControlResult>('host.engine.control', { mode, command: 'test', params }).then(
			(result) => {
				setTestMessage(result.success ? { level: 'success', message: 'Connection successful!' } : { level: 'error', message: result.error || 'Connection failed' });
				if (result.success) setTimeout(() => setTestMessage(null), 5000);
			},
			(error: unknown) => setTestMessage({ level: 'error', message: error instanceof Error ? error.message : String(error) })
		);
	};

	/**
	 * Probe a group's cloud target for SaaS compatibility. The previous
	 * result stays on screen until the fresh one arrives (no flicker); a
	 * stale result (an older probe resolving late) is dropped by sequence.
	 */
	const handleProbeCloudServer = useCallback(
		(group: 'development' | 'deployment', cloudUrl: string): void => {
			const seq = ++probeSeqRef.current[group];
			probedUrlRef.current[group] = cloudUrl;
			const setProbe = group === 'development' ? setDevProbe : setDeployProbe;
			req<ServerProbeResult>('host.server.probe', { hostUrl: cloudUrl }).then(
				(info) => {
					if (probeSeqRef.current[group] !== seq) return;
					const unreachable = Boolean(info.unreachable);
					setProbe({ isSaas: unreachable ? undefined : (info.capabilities || []).includes('saas'), unreachable });
				},
				() => {
					if (probeSeqRef.current[group] !== seq) return;
					setProbe({ isSaas: undefined, unreachable: true });
				}
			);
		},
		[req]
	);

	// A probe's verdict is a fact about one moment. When the connection comes
	// up or goes down the server's state has changed, so each group's last
	// address is probed again rather than left showing the old verdict.
	useEffect(() => {
		const reprobe = (): void => {
			for (const group of ['development', 'deployment'] as const) {
				const url = probedUrlRef.current[group];
				if (url) handleProbeCloudServer(group, url);
			}
		};
		const offs = [cm.on('shell:connected', reprobe), cm.on('shell:disconnected', reprobe)];
		return () => offs.forEach((off) => off());
	}, [cm, handleProbeCloudServer]);

	/**
	 * Clear stored credentials
	 */
	const handleClearCredentials = (): void => {
		// Clear the API key from local state and ask the host to delete it
		setSettings((prev) => ({
			...prev,
			development: { ...prev.development, apiKey: '', hasApiKey: false },
		}));
		req<{ hasApiKey: boolean }>('host.settings.clearCredentials').then(
			(r) => {
				if (r.hasApiKey) setMessage({ level: 'error', message: 'API Key may not have been fully cleared - please try again' });
			},
			(error: unknown) => setMessage({ level: 'error', message: `Failed to clear API key: ${error instanceof Error ? error.message : String(error)}` })
		);
	};

	/**
	 * Merge partial changes into settings state.
	 *
	 * Deep-merges nested `development` and `deployment` groups so callers
	 * can pass e.g. `{ development: { connectionMode: 'cloud' } }` without
	 * losing other group fields. Also triggers side effects like version
	 * fetching when modes that need engine versions are selected.
	 */
	const handleSettingsChange = (changes: Partial<SettingsData>): void => {
		setDirty(true);
		// Clear stale test results when the user switches mode —
		// previous test output is no longer relevant to the new mode
		if (changes.development?.connectionMode || changes.deployment?.connectionMode) {
			setTestMessage(null);
		}
		setSettings((prev) => {
			const next = { ...prev };

			// Deep-merge development group
			if (changes.development) {
				next.development = { ...prev.development, ...changes.development };
				if (changes.development.local) {
					next.development.local = { ...prev.development.local, ...changes.development.local };
				}
			}

			// Deep-merge deployment group
			if (changes.deployment) {
				next.deployment = { ...prev.deployment, ...changes.deployment };
				if (changes.deployment.local) {
					next.deployment.local = { ...prev.deployment.local, ...changes.deployment.local };
				}
			}

			// Top-level fields
			const { development, deployment, ...topLevel } = changes;
			Object.assign(next, topLevel);

			return next;
		});
		// Side effects: refresh versions when switching to any mode that
		// needs them (outside the updater — updaters must stay pure). The
		// host caches results, so repeated calls are cheap.
		const devMode = changes.development?.connectionMode;
		const depMode = changes.deployment?.connectionMode;
		const needsVersions = ['local', 'service', 'docker'];
		if ((devMode && needsVersions.includes(devMode)) || (depMode && needsVersions.includes(depMode))) {
			fetchVersions();
		}
	};

	// ========================================================================
	// DOCKER / SERVICE VERSION OPTIONS
	// ========================================================================

	const dockerVersionOptions: VersionOption[] = [{ value: 'latest', label: '<Latest>' }, { value: 'prerelease', label: '<Prerelease>' }, ...dockerTags.filter((t) => t !== 'latest' && t !== 'prerelease').map((t) => ({ value: t, label: t }))];

	const serviceVersionOptions: VersionOption[] = [{ value: 'latest', label: '<Latest>' }, { value: 'prerelease', label: '<Prerelease>' }, ...engineVersions.map((v) => ({ value: v.tag_name, label: v.tag_name.replace(/^server-/, '') }))];

	// ========================================================================
	// DOCKER / SERVICE ACTION HANDLERS
	// ========================================================================

	// ── Sudo entry (Linux/macOS service lifecycle) ──────────────────────────
	// host.engine.control answers { needsSudo } when sudo would prompt; the
	// ServicePanel shows its in-panel password field and the parked command
	// is re-sent with params.sudoPassword on submit.
	const [sudoPromptVisible, setSudoPromptVisible] = useState(false);
	const [sudoPasswordInput, setSudoPasswordInput] = useState('');
	const pendingSudoRef = useRef<{ mode: 'docker' | 'service'; command: 'install' | 'update' | 'remove' | 'start' | 'stop'; params: Record<string, unknown> } | null>(null);

	/**
	 * Runs one docker/service control: sets the mode's busy/action state and
	 * requests `host.engine.control`. Progress streams in on
	 * `host.engine.progress`; the request's own result clears the busy state.
	 * A `needsSudo` answer parks the command and opens the sudo entry instead.
	 */
	const runEngineControl = (mode: 'docker' | 'service', actionType: 'install' | 'update' | 'remove' | 'start' | 'stop', params: Record<string, unknown>): void => {
		const setBusy = mode === 'docker' ? setDockerBusy : setServiceBusy;
		const setAction = mode === 'docker' ? setDockerAction : setServiceAction;
		const setError = mode === 'docker' ? setDockerError : setServiceError;
		const setProgress = mode === 'docker' ? setDockerProgress : setServiceProgress;

		setBusy(true);
		setAction(actionType);
		setError(null);

		const finish = (error?: string): void => {
			setBusy(false);
			setAction(null);
			setProgress(null);
			if (error) setError(error);
		};
		req<EngineControlResult>('host.engine.control', { mode, command: actionType, params }).then(
			(result) => {
				if (result.needsSudo) {
					pendingSudoRef.current = { mode, command: actionType, params };
					setSudoPromptVisible(true);
					finish();
					return;
				}
				finish(result.success ? undefined : result.error || 'Operation failed');
			},
			(error: unknown) => finish(error instanceof Error ? error.message : String(error))
		);
	};

	/** Factory for the panels' zero-arg action callbacks — attaches the
	 *  selected version (for install/update) and runs the control. */
	const makeEngineHandler = (mode: 'docker' | 'service', actionType: 'install' | 'update' | 'remove' | 'start' | 'stop') => () => {
		const selectedVersion = mode === 'docker' ? dockerSelectedVersion : serviceSelectedVersion;
		const params: Record<string, unknown> = {};
		if (actionType === 'install' || actionType === 'update') {
			params.version = selectedVersion;
		}
		runEngineControl(mode, actionType, params);
	};

	/** The sudo entry's Continue — re-sends the parked command with the password. */
	const handleSudoSubmit = (): void => {
		const pending = pendingSudoRef.current;
		const password = sudoPasswordInput;
		pendingSudoRef.current = null;
		setSudoPasswordInput('');
		setSudoPromptVisible(false);
		if (!pending) return;
		runEngineControl(pending.mode, pending.command, { ...pending.params, sudoPassword: password });
	};

	const makeDockerHandler = (actionType: 'install' | 'update' | 'remove' | 'start' | 'stop') => makeEngineHandler('docker', actionType);
	const makeServiceHandler = (actionType: 'install' | 'update' | 'remove' | 'start' | 'stop') => makeEngineHandler('service', actionType);

	// ========================================================================
	// SETTINGS REGISTRY + MIRRORED VALUE STORES
	// ========================================================================

	// This realm's registered contributions (the module-scope registrations
	// above; a live feed so a future cross-realm source slots in unchanged).
	const [contributions, setContributions] = useState(() => getSettingsContributions());
	useEffect(() => onSettingsContributionsChanged(() => setContributions(getSettingsContributions())), []);

	// Account-mirrored apps — desktop apps with `contributes.configuration`
	// surface their sections here exactly as on the cloud.
	const [accountApps, setAccountApps] = useState<AppManifestEntry[]>(() => (cm.getAccountInfo()?.apps ?? []) as AppManifestEntry[]);
	useEffect(() => cm.on('shell:accountUpdate', () => setAccountApps((cm.getAccountInfo()?.apps ?? []) as AppManifestEntry[])), [cm]);

	const settingsRegistry = useMemo(
		() => buildSettingsRegistry(accountApps, { shell: 'vscode', contributions }),
		[accountApps, contributions],
	);

	// Values: workspace/user overrides over the per-partition mirror topics;
	// writes route to the owner partition the same way the cloud routes them.
	const { overrides, updateSetting } = useMirroredWorkspaceSettings(cm, settingsRegistry);

	// ── Checkout callbacks (passed to CloudPanel) — the realm client ─────────
	const needClient = useCallback(() => {
		const client = cm.getClient();
		if (!client || !cm.isConnected()) throw new Error('Not connected to server');
		return client;
	}, [cm]);

	const handleFetchPlans = useCallback((): Promise<CheckoutPlan[]> => {
		return needClient().billing.getProductPrices(PLATFORM_APP_ID) as Promise<CheckoutPlan[]>;
	}, [needClient]);

	const handleCreateCheckout = useCallback(
		(priceId: string): Promise<{ clientSecret: string; subscriptionId: string }> => {
			const orgId = cm.getAccountInfo()?.organization?.id;
			if (!orgId) return Promise.reject(new Error('No organisation found'));
			return needClient().billing.createCheckoutSession(orgId, PLATFORM_APP_ID, priceId) as Promise<{ clientSecret: string; subscriptionId: string }>;
		},
		[cm, needClient]
	);

	const handleConfirmPending = useCallback(
		async (subscriptionId: string, priceId: string): Promise<void> => {
			// No SDK method exists for confirm_pending; wrap the public call()
			// exactly as BillingApi wraps its other verbs.
			await needClient().call('rrext_account_billing', { subcommand: 'confirm_pending', appId: PLATFORM_APP_ID, subscriptionId, priceId });
		},
		[needClient]
	);

	const handleCheckoutSuccess = useCallback(() => {
		setSubscribed(true);
	}, []);

	// ── Cloud auth actions — staged on the host, status arrives on the push.
	// Sign-in targets the form's CURRENT effective server — the saved config
	// lags until Save, and exchanging the OAuth code against the wrong server
	// mints the wrong session.
	const handleCloudSignIn = (group: 'development' | 'deployment'): void => {
		const g = settings[group];
		cm.emitOp('host.cloud.signIn', { cloudUrl: (g.useCustomServer && g.cloudUrl) || g.defaultCloudUrl });
	};
	const handleCloudSignOut = (): void => cm.emitOp('host.cloud.signOutStaged', {});
	const handleCloudUndoPending = (): void => cm.emitOp('host.cloud.clearPending', {});

	// ========================================================================
	// RENDER
	// ========================================================================

	// The connection pages' shared footer — Save & Reconnect applies the whole
	// connection blob (atomic persist + staged cloud-auth commit + engine
	// reconcile), exactly the old page-level footer's semantics, now rendered
	// inside whichever Connections section is open while the blob is dirty.
	const connectionsFooter = dirty ? (
		<div style={settingsFooterStyles.bar}>
			<button style={settingsFooterStyles.cancel} onClick={handleCancelSettings}>
				Cancel
			</button>
			<button style={settingsFooterStyles.save} onClick={handleSaveSettings}>
				Save &amp; Reconnect
			</button>
		</div>
	) : null;

	// The two Connections rich sections — self-managed panes beside the schema
	// sections, rebuilt from the same state the old tabs rendered.
	const extraSections = useMemo<SettingsRichSection[]>(
		() => [
			{
				id: 'host:development',
				title: 'Development',
				group: CONNECTIONS_GROUP,
				render: () => (
					<div style={commonStyles.tabContent}>
						<MessageDisplay message={message} />
						<ConnectionSettings
							settings={settings}
							onSettingsChange={handleSettingsChange}
							onClearCredentials={handleClearCredentials}
							onTestConnection={handleTestConnection}
							testMessage={testMessage}
							engineVersions={engineVersions}
							engineVersionsLoading={engineVersionsLoading}
							cloudSignedIn={cloudSignedIn}
							cloudUserName={cloudUserName}
							cloudSignedInUrl={cloudSignedInUrl}
							cloudWaitlisted={cloudWaitlisted}
							cloudWaitlistedName={cloudWaitlistedName}
							onCloudSignIn={() => handleCloudSignIn('development')}
							onCloudSignOut={handleCloudSignOut}
							cloudPending={cloudPending}
							onCloudUndoPending={handleCloudUndoPending}
							onProbeCloudServer={(url) => handleProbeCloudServer('development', url)}
							isSaas={devProbe.isSaas}
							probeUnreachable={devProbe.unreachable}
							credentialRefused={refusalDescribesDraft(credentialRefused.development, savedSettingsRef.current?.development, settings.development)}
							dockerStatus={dockerStatus}
							dockerProgress={dockerProgress}
							dockerError={dockerError}
							dockerBusy={dockerBusy}
							dockerAction={dockerAction}
							dockerVersions={dockerVersionOptions}
							dockerSelectedVersion={dockerSelectedVersion}
							onDockerVersionChange={setDockerSelectedVersion}
							onDockerInstall={makeDockerHandler('install')}
							onDockerUpdate={makeDockerHandler('update')}
							onDockerRemove={makeDockerHandler('remove')}
							onDockerStart={makeDockerHandler('start')}
							onDockerStop={makeDockerHandler('stop')}
							serviceStatus={serviceStatus}
							serviceProgress={serviceProgress}
							serviceError={serviceError}
							serviceBusy={serviceBusy}
							serviceAction={serviceAction}
							serviceVersions={serviceVersionOptions}
							serviceSelectedVersion={serviceSelectedVersion}
							onServiceVersionChange={setServiceSelectedVersion}
							onServiceInstall={makeServiceHandler('install')}
							onServiceUpdate={makeServiceHandler('update')}
							onServiceRemove={makeServiceHandler('remove')}
							onServiceStart={makeServiceHandler('start')}
							onServiceStop={makeServiceHandler('stop')}
							sudoPromptVisible={sudoPromptVisible}
							sudoPasswordInput={sudoPasswordInput}
							onSudoPasswordChange={setSudoPasswordInput}
							onSudoSubmit={handleSudoSubmit}
							isSubscribed={subscribed}
							onFetchPlans={handleFetchPlans}
							onCreateCheckout={handleCreateCheckout}
							onConfirmPending={handleConfirmPending}
							onCheckoutSuccess={handleCheckoutSuccess}
						/>
						{connectionsFooter}
					</div>
				),
			},
			{
				id: 'host:deployment',
				title: 'Deployment',
				group: CONNECTIONS_GROUP,
				render: () => (
					<div style={commonStyles.tabContent}>
						<MessageDisplay message={message} />
						<DeploySettings
							settings={settings}
							onSettingsChange={handleSettingsChange}
							engineVersions={engineVersions}
							engineVersionsLoading={engineVersionsLoading}
							onClearCredentials={handleClearCredentials}
							onTestConnection={handleTestConnection}
							testMessage={testMessage}
							cloudSignedIn={cloudSignedIn}
							cloudUserName={cloudUserName}
							cloudSignedInUrl={cloudSignedInUrl}
							cloudWaitlisted={cloudWaitlisted}
							cloudWaitlistedName={cloudWaitlistedName}
							onCloudSignIn={() => handleCloudSignIn('deployment')}
							onCloudSignOut={handleCloudSignOut}
							cloudPending={cloudPending}
							onCloudUndoPending={handleCloudUndoPending}
							onProbeCloudServer={(url) => handleProbeCloudServer('deployment', url)}
							isSaas={deployProbe.isSaas}
							probeUnreachable={deployProbe.unreachable}
							credentialRefused={refusalDescribesDraft(credentialRefused.deployment, savedSettingsRef.current?.deployment, settings.deployment)}
							dockerStatus={dockerStatus}
							dockerProgress={dockerProgress}
							dockerError={dockerError}
							dockerBusy={dockerBusy}
							dockerAction={dockerAction}
							dockerVersions={dockerVersionOptions}
							dockerSelectedVersion={dockerSelectedVersion}
							onDockerVersionChange={setDockerSelectedVersion}
							onDockerInstall={makeDockerHandler('install')}
							onDockerUpdate={makeDockerHandler('update')}
							onDockerRemove={makeDockerHandler('remove')}
							onDockerStart={makeDockerHandler('start')}
							onDockerStop={makeDockerHandler('stop')}
							serviceStatus={serviceStatus}
							serviceProgress={serviceProgress}
							serviceError={serviceError}
							serviceBusy={serviceBusy}
							serviceAction={serviceAction}
							serviceVersions={serviceVersionOptions}
							serviceSelectedVersion={serviceSelectedVersion}
							onServiceVersionChange={setServiceSelectedVersion}
							onServiceInstall={makeServiceHandler('install')}
							onServiceUpdate={makeServiceHandler('update')}
							onServiceRemove={makeServiceHandler('remove')}
							onServiceStart={makeServiceHandler('start')}
							onServiceStop={makeServiceHandler('stop')}
							sudoPromptVisible={sudoPromptVisible}
							sudoPasswordInput={sudoPasswordInput}
							onSudoPasswordChange={setSudoPasswordInput}
							onSudoSubmit={handleSudoSubmit}
							isSubscribed={subscribed}
							onFetchPlans={handleFetchPlans}
							onCreateCheckout={handleCreateCheckout}
							onConfirmPending={handleConfirmPending}
							onCheckoutSuccess={handleCheckoutSuccess}
						/>
						{connectionsFooter}
					</div>
				),
			},
		],
		// eslint-disable-next-line react-hooks/exhaustive-deps
		[settings, dirty, message, testMessage, engineVersions, engineVersionsLoading, devProbe, deployProbe, credentialRefused, cloudSignedIn, cloudUserName, cloudSignedInUrl, cloudWaitlisted, cloudWaitlistedName, cloudPending, subscribed, dockerStatus, dockerProgress, dockerError, dockerBusy, dockerAction, dockerSelectedVersion, serviceStatus, serviceProgress, serviceError, serviceBusy, serviceAction, serviceSelectedVersion, dockerTags, sudoPromptVisible, sudoPasswordInput]
	);

	// Account group — Profile (identity + workspace master card, absorbing the
	// old Organization/Teams/Members tabs), Billing, API Keys. Only with a
	// signed-in account (the old page was gated on the cloud connection too).
	// The workspace-switch guard auto-discards a dirty schema draft: webviews
	// have no window.confirm, and a workspace-A draft must never save into
	// workspace B (the switch triggers a full reconnect anyway).
	const accountSections = useMemo<SettingsRichSection[]>(() => {
		if (!account?.organization) return [];
		const guardOf = (ctx?: ISettingsRichContext) => () => {
			if (ctx?.isDirty()) ctx.discardDraft();
			return true;
		};
		return [
			{
				id: 'account:profile', title: 'Profile', group: ACCOUNT_GROUP, order: 10,
				render: (ctx) => <AccountProvider embeddedSection="profile" confirmWorkspaceSwitch={guardOf(ctx)} {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
			},
			{
				id: 'account:billing', title: 'Billing', group: ACCOUNT_GROUP, order: 10,
				render: (ctx) => <AccountProvider embeddedSection="billing" onSubscribe={handleAccountSubscribe} {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
			},
			{
				id: 'account:keys', title: 'API Keys', group: ACCOUNT_GROUP, order: 10,
				render: (ctx) => <AccountProvider embeddedSection="api-keys" {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
			},
		];
	}, [account?.organization, handleAccountSubscribe]);

	const allSections = useMemo<SettingsRichSection[]>(() => [...extraSections, ...accountSections], [extraSections, accountSections]);

	return (
		<div style={commonStyles.columnFill}>
			{/* ── The unified settings page: schema sections (Rocket Builder,
			     Integrations, desktop apps) + the Connections rich sections. ── */}
			<div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
				<OAuthEnvProvider value={oauthEnv}>
					<SettingsPage
						registry={settingsRegistry}
						overrides={overrides}
						updateSetting={updateSetting}
						extraSections={allSections}
						{...(initialSection !== undefined ? { initialSectionId: initialSection } : {})}
					/>
				</OAuthEnvProvider>
			</div>

			{/* ── Checkout (the Billing section's Subscribe → shell:subscribe) ── */}
			<CheckoutFlow stripeKey={stripe?.key ?? ''} orgId={checkoutOrgId} />
			{showUnavailable && <CheckoutUnavailableNotice reason={stripe?.reason} onClose={() => setShowUnavailable(false)} />}
		</div>
	);
};

export default Settings;
