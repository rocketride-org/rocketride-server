// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The developer-id gate: on SaaS, nothing else shows until the signed-in
 * organization has a developer id.
 *
 * Every run and app is named `<developerId>.<pipeline>.<source>`, and the
 * id is the organization's: an org admin claims it once and it cannot be
 * changed afterwards. Until it is set the server refuses every run, deploy
 * and publish, so Rocket Builder and the VS Code views that edit or run
 * open on this page instead. It is the ONE place the id is
 * registered in those surfaces.
 *
 * - An org admin (or a viewer the host cannot place) gets the claim form:
 *   the public name (required, a real one: the workspace is renamed to it
 *   before the claim when it differs), the id, Register (Enter submits), and
 *   the server's refusal in place.
 * - A member is told only an admin of the workspace can set it, and no one
 *   is named.
 *
 * The decision is `developerGateOf`'s, kept current by `watchDeveloperGate`
 * over the shell's ConnectionManager (the root realm in rocket-ui, the bus
 * mirror in a VS Code webview): offline and OSS pass, a connected account
 * not known yet shows a neutral loading state, and the gate shuts for a
 * SaaS organization with no id. A registration made here opens it at once
 * (`noteRegistered`), before the account push names the id.
 *
 * Shell controls only: Card, InputField, Button, EmptyState.
 */

import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, ConnectionManager, EmptyState, InputField } from 'shell';

import { currentAccountOf, developerGateOf, isDefaultWorkspaceName, isValidDeveloperId, noteRegistered, PUBLIC_NAME_MAX, publicNameDefault, publicNameProblem } from '../developerRequired';
import type { IDeveloperGate } from '../developerRequired';
import { DEVELOPER_STATUS_TIMEOUT_MS, watchDeveloperGate } from '../developerGateWatch';
import type { IDeveloperGateWatch } from '../developerGateWatch';
import { useDeveloperRegistration, withClaimRecheck } from '../../appdev/views/useDeveloperRegistration';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Longest wait for a register request (the App Builder's bound; under the bus's 120 s). */
const DEVELOPER_REGISTER_TIMEOUT_MS = 30_000;

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	page: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		flex: 1,
		minHeight: 0,
		height: '100%',
		boxSizing: 'border-box',
		padding: 16,
		overflow: 'auto',
	},
	card: {
		width: '100%',
		maxWidth: 520,
	},
	text: {
		margin: '0 0 10px',
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-primary)',
	},
	note: {
		margin: '0 0 10px',
		fontSize: 12,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	},
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		marginTop: 4,
	},
	field: {
		flex: 1,
		minWidth: 0,
	},
	label: {
		display: 'block',
		margin: '4px 0 4px',
		fontSize: 12,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	},
	fieldError: {
		margin: '4px 0 10px',
		fontSize: 12,
		color: 'var(--rr-color-error)',
	},
	error: {
		marginTop: 8,
		fontSize: 12,
		color: 'var(--rr-color-error)',
	},
};

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link DeveloperIdGatePage}. */
export interface IDeveloperIdGatePageProps {
	/** What the gate decided for the signed-in account (developerGateOf). */
	gate: IDeveloperGate;
	/** Called once an id is registered (or found registered after a failed claim), after it is remembered for the organization. */
	onRegistered?: () => void;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The signed-in person's display name, or undefined when the realm cannot say.
 *
 * @returns The name.
 */
function personName(): string | undefined {
	try {
		return currentAccountOf<{ displayName?: string }>(ConnectionManager.getInstance())?.displayName;
	} catch {
		return undefined;
	}
}

// =============================================================================
// PAGE
// =============================================================================

/**
 * The gate page: why the id comes first, and the claim form for an admin
 * or the admins' names for a member. A host that must place the page
 * itself (beside its own chrome) renders this; others use
 * {@link useDeveloperIdGate}.
 *
 * @param props - See {@link IDeveloperIdGatePageProps}.
 * @returns The page.
 */
export const DeveloperIdGatePage: React.FC<IDeveloperIdGatePageProps> = ({ gate, onRegistered }) => {
	const { canRegister, organizationId, organizationName } = gate;
	const nameId = useId();

	// ── Admin: the public name, per organization (an empty one shows no problem until typed in) ──

	const [nameEdit, setNameEdit] = useState<{ organizationId: string | undefined; value: string } | null>(null);
	const edited = nameEdit !== null && nameEdit.organizationId === organizationId;
	const publicName = edited ? nameEdit.value : publicNameDefault(organizationName, personName());
	const nameProblem = publicNameProblem(publicName);
	const nameError = edited || publicName ? nameProblem : '';

	// ── Admin: the claim ──────────────────────────────────────────────────

	/** Claims the id on the shared client, remembering it for the organization it was claimed for. */
	const register = useCallback(
		async (developerId: string): Promise<string> => {
			const cm = ConnectionManager.getInstance();
			const client = cm.getClient();
			if (!client) throw new Error('Not connected to server');
			// The organization this registration is for, read before the call
			const claimedFor = currentAccountOf(cm)?.organization?.id;
			const remember = (registered: string): void => {
				noteRegistered(claimedFor, registered);
				onRegistered?.();
			};
			// A claim that timed out may still have landed: a rejected claim
			// re-reads the id, and an id found then opens the gate too
			const claim = withClaimRecheck(
				async (id: string): Promise<string> => {
					const res = await client.registerDeveloper(id, { timeout: DEVELOPER_REGISTER_TIMEOUT_MS });
					return typeof res?.developerId === 'string' && res.developerId ? res.developerId : id;
				},
				async () => (await client.developerStatus({ timeout: DEVELOPER_STATUS_TIMEOUT_MS }))?.developerId ?? '',
				remember
			);
			// The public name first: the workspace takes it when it differs (kept if the claim then fails)
			const renameFor = claimedFor ?? organizationId;
			if (renameFor && publicName.trim() !== (organizationName ?? '')) {
				await client.account.updateOrgName(renameFor, publicName.trim(), { timeout: DEVELOPER_REGISTER_TIMEOUT_MS });
			}
			const registered = await claim(developerId);
			remember(registered);
			return registered;
		},
		[onRegistered, publicName, organizationId, organizationName]
	);
	const registration = useDeveloperRegistration(register, isValidDeveloperId);
	const slug = registration.slug.trim();
	const slugValid = isValidDeveloperId(slug);

	// ── Render ────────────────────────────────────────────────────────────

	// A named organization reads as one; a personal workspace (no name, or the one sign-up gave it) as "your workspace"
	const company = !!organizationName && !isDefaultWorkspaceName(organizationName);
	const unit = company ? 'organization' : 'workspace';
	const who = company ? `${organizationName} has no developer id yet.` : 'Your workspace has no developer id yet.';
	return (
		<div style={styles.page}>
			<div style={styles.card}>
				<Card header={`Register your ${unit}'s developer id`}>
					<p style={styles.text}>{who} Every run and every app is named &lt;developerId&gt;.&lt;pipeline&gt;.&lt;source&gt;, so nothing runs, deploys or publishes until it is set.</p>
					<p style={styles.note}>{`It is set once for the whole ${unit} and cannot be changed afterwards.`}</p>
					{canRegister !== false ? (
						<>
							<label htmlFor={`${nameId}-name`} style={styles.label}>
								Public name
							</label>
							<InputField
								id={`${nameId}-name`}
								value={publicName}
								maxLength={PUBLIC_NAME_MAX}
								aria-describedby={nameError ? `${nameId}-error ${nameId}-note` : `${nameId}-note`}
								onChange={(e) => setNameEdit({ organizationId, value: e.target.value })}
								disabled={registration.busy}
								autoFocus
							/>
							{nameError ? (
								<div id={`${nameId}-error`} role="alert" style={styles.fieldError}>
									{nameError}
								</div>
							) : null}
							<p id={`${nameId}-note`} style={styles.note}>
								People see this on everything you publish. You can change it later.
							</p>
							<label htmlFor={`${nameId}-id`} style={styles.label}>
								Developer id
							</label>
							<div style={styles.row}>
								<div style={styles.field}>
									<InputField
										id={`${nameId}-id`}
										placeholder="developer id (e.g. acme_labs)"
										value={registration.slug}
										onChange={(e) => registration.setSlug(e.target.value)}
										onKeyDown={(e) => {
											if (e.key !== 'Enter') return;
											e.preventDefault();
											if (!registration.busy && slugValid && !nameProblem) void registration.submit();
										}}
										disabled={registration.busy}
									/>
								</div>
								<Button variant="primary" disabled={registration.busy || !slugValid || !!nameProblem} onClick={() => void registration.submit()}>
									{registration.busy ? 'Registering…' : 'Register'}
								</Button>
							</div>
							{slug && !slugValid ? <div style={styles.note}>Lowercase letters and underscores, starting with a letter.</div> : null}
							{registration.error ? <div style={styles.error}>{registration.error}</div> : null}
						</>
					) : (
						<p style={styles.text}>Only an admin of your workspace can set it.</p>
					)}
				</Card>
			</div>
		</div>
	);
};

/**
 * The neutral state while the connected account is not known yet (or its
 * developer id is being asked of the server): no product UI shows before
 * the gate can decide.
 *
 * @returns The loading state.
 */
export const DeveloperIdGateLoading: React.FC = () => (
	<div style={styles.page}>
		<EmptyState title="Loading your account…" />
	</div>
);

// =============================================================================
// HOOK
// =============================================================================

/**
 * The developer-id gate for the signed-in account.
 *
 * Decides at once from what the realm holds (on() does not replay), then
 * follows `watchDeveloperGate`: account pushes, connection changes (a
 * sign-out clears the gate without an account push), the developer_status
 * answer when the account omits the id, and a registration made on the
 * page (the push lags it).
 *
 * @returns Null for the product; otherwise the loading state or the gate page, to render in place of the UI.
 */
export function useDeveloperIdGate(): React.ReactElement | null {
	const watchRef = useRef<IDeveloperGateWatch | null>(null);
	// The first decision, made during the first render (pure: no subscription)
	// so no product UI flashes before it; an account that omits the id is
	// 'loading' here until the watch's lookup answers
	const [gate, setGate] = useState<IDeveloperGate>(() => {
		const cm = ConnectionManager.getInstance();
		return developerGateOf({ connected: cm.isConnected(), statusKnown: cm.isStatusKnown(), account: currentAccountOf(cm) });
	});
	useEffect(() => {
		const watch = watchDeveloperGate(ConnectionManager.getInstance(), setGate);
		watchRef.current = watch;
		// Whatever changed between the first render and this subscription
		setGate(watch.current());
		return () => {
			watch.dispose();
			watchRef.current = null;
		};
	}, []);
	const onRegistered = useCallback((): void => watchRef.current?.refresh(), []);

	if (gate.state === 'pass') return null;
	if (gate.state === 'loading') return <DeveloperIdGateLoading />;
	return <DeveloperIdGatePage gate={gate} onRegistered={onRegistered} />;
}

export default DeveloperIdGatePage;
