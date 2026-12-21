// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// ACCOUNT VIEW — thin shell wrapper around shared AccountView.
//
// Owns all account/billing data fetching and event wiring; passes pure data
// and async callbacks down to the host-agnostic AccountView.
//
// REALM-AGNOSTIC BY CONSTRUCTION: every engine call goes through the
// realm's own RocketRideClient (`client.account.*` / `client.billing.*`).
// At a framework root that is the real client; in a socketless webview
// realm it is the realm client, whose requests ride the bridge to the
// root's socket. Identity falls back from ShellIdentityContext (cloud
// Shell) to the realm's mirrored account info, and the workspace manifest
// is optional, so the SAME component renders in the cloud overlay and in a
// VS Code page webview unchanged.
// =============================================================================

import React, { useState, useEffect, useCallback, useMemo, useRef, CSSProperties } from 'react';
import AccountView from '../modules/account/AccountView';
import { monthPeriod } from '../modules/billing/components/publicationUsage';
import { createLoadGenerations, settleProductPrices, settlePublicationUsage } from '../modules/billing/components/billingLoad';
import { PLATFORM_APP_ID } from '../modules/billing/platform';
import { purchaseTopupPack } from '../modules/billing/topupPurchase';
import type { IBillingReads } from '../modules/account/components/billingReads';
import type { IDataGridPageRequest } from '../components/data-grid/DataGrid';
import type { ConnectResult, AccountSection, ApiKeyRecord, OrgDetail, MemberRecord, TeamRecord, TeamDetail, ProfileUpdate, BillingDetail, CreditBalance, PublicationUsage, TransactionsResult, UsageRollup } from 'rocketride';
import { useShellConnection } from '../connection/ConnectionContext';
import { useAuthUser, useLogout } from '../hooks/useAuthUser';
import { ConnectionManager } from '../connection/connection';
import { useOptionalWorkspace } from '../components/workspace/WorkspaceContext';

// =============================================================================
// STYLES
// =============================================================================

const accountStyles = {
	root: {
		position: 'relative',
		width: '100%',
		height: '100%',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Optional host wiring. */
export interface IAccountProviderProps {
	/** Starts a subscription flow (e.g. emit shell:subscribe toward a mounted
	 *  CheckoutFlow). Absent = no subscribe CTA, matching prior behavior. */
	onSubscribe?: () => void;
	/** Render ONE collapsed pane (the Settings page's Account group) instead
	 *  of the classic 6-tab view, and load only that pane's data. */
	embeddedSection?: 'profile' | 'billing' | 'api-keys';
	/** Settings-nav navigation for embedded cross-links (workspace chip). */
	onNavigateSection?: (sectionId: string) => void;
	/** Pre-switch guard: a false return aborts a workspace switch (the
	 *  Settings page uses it so a dirty draft is never saved into the wrong
	 *  workspace — confirm-and-discard before the switch commits). */
	confirmWorkspaceSwitch?: () => boolean;
}

/**
 * AccountView wrapper for any framework realm.
 *
 * Fetches account data via brokered `client.account.*` / `client.billing.*`
 * bus ops and delegates all rendering to the shared AccountView. Listens for
 * `shell:accountUpdate` events to keep the profile in sync with
 * server-pushed updates (socket-fed at a root; mirror-fed in a spoke realm).
 */
const AccountProvider: React.FC<IAccountProviderProps> = ({ onSubscribe, embeddedSection, onNavigateSection, confirmWorkspaceSwitch }) => {
	// The realm's own client — null until connected AND (off-root) mirrored.
	const { client: shellClient, isConnected } = useShellConnection();
	const client = isConnected ? shellClient : null;
	const ctxUser = useAuthUser();
	const logout = useLogout();
	const appManifest = useOptionalWorkspace()?.appManifest ?? [];

	// ── Navigation state ────────────────────────────────────────────────────
	// Embedded mode pins the section (the Settings nav owns navigation), which
	// also keys the per-section refresh map and the billing event monitor.
	const [section, setSection] = useState<AccountSection>(embeddedSection ?? 'profile');
	const [activeTeamId, setActiveTeamId] = useState<string | null>(null);

	// ── Data ────────────────────────────────────────────────────────────────
	const [profile, setProfile] = useState<ConnectResult | null>(null);
	const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
	const [org, setOrg] = useState<OrgDetail | null>(null);
	const [members, setMembers] = useState<MemberRecord[]>([]);
	const [teams, setTeams] = useState<TeamRecord[]>([]);
	const [teamDetail, setTeamDetail] = useState<TeamDetail | null>(null);

	// Identity: the cloud Shell injects it via context; a page realm has no
	// Shell in its tree, so fall back to the mirrored/cached account info.
	const [mirrorUser, setMirrorUser] = useState<ConnectResult | null>(() => ConnectionManager.getInstance().getAccountInfo() ?? null);
	const authUser = ctxUser ?? mirrorUser;

	// ── Billing data ────────────────────────────────────────────────────────
	const [subscriptions, setSubscriptions] = useState<BillingDetail[]>([]);
	const [billingLoading, setBillingLoading] = useState(true);
	const [billingError, setBillingError] = useState<string | null>(null);
	const [creditBalance, setCreditBalance] = useState<CreditBalance | null>((authUser as { credits?: CreditBalance })?.credits ?? null);
	const [allPlans, setAllPlans] = useState<any[]>([]);
	// Why the price read failed; null when it answered, packs or none.
	const [pricesError, setPricesError] = useState<string | null>(null);
	const [transactions, setTransactions] = useState<TransactionsResult | null>(null);
	const [usageByUser, setUsageByUser] = useState<UsageRollup[]>([]);
	const [usageByTeam, setUsageByTeam] = useState<UsageRollup[]>([]);
	const [usageByPublication, setUsageByPublication] = useState<PublicationUsage[]>([]);
	const [publicationPeriod, setPublicationPeriod] = useState<string | undefined>(undefined);
	// Why the served-by-publication read failed; null when it answered, rows or none.
	const [publicationError, setPublicationError] = useState<string | null>(null);
	const [dashboardLoading, setDashboardLoading] = useState(false);

	// ── Section load error ──────────────────────────────────────────────────
	const [sectionError, setSectionError] = useState<string | null>(null);

	// Only the most recent profile request may update state (see loadProfile).
	const profileRequestSeq = useRef(0);
	// Only the most recent billing load may commit (see loadBilling): billing
	// events start loads without an org change, so two may overlap.
	const billingLoads = useRef(createLoadGenerations());

	// Keep profile in sync with server-pushed account updates and bump the
	// reload counter to re-fetch the active section. A push is newer than any
	// profile request already in flight, so it supersedes them: an older
	// response that lands afterwards is dropped rather than restoring the
	// state the push just replaced (e.g. the team order before a save).
	useEffect(
		() =>
			ConnectionManager.getInstance().on('shell:accountUpdate', (data) => {
				profileRequestSeq.current++;
				setProfile(data);
				setMirrorUser(data);
				setReloadCounter((n) => n + 1);
			}),
		[]
	);

	// Bumped by shell:accountUpdate — added to section-load effect deps so
	// the currently visible section re-fetches its data (teams, members, etc.)
	const [reloadCounter, setReloadCounter] = useState(0);

	// ── Data loaders ────────────────────────────────────────────────────────

	/** Derives the orgId from the auth user's organization. */
	const orgId = authUser?.organization?.id ?? '';

	/** Extracts a human-readable message from a thrown value. */
	const errMsg = (e: unknown): string => (e instanceof Error ? e.message : String(e));

	/**
	 * Fetches the current user's profile from the server. Resolves true on
	 * success; a failure is surfaced as sectionError and resolves false so a
	 * caller that depends on the refresh (e.g. leaving an org) can tell.
	 * Only the most recent request may update state: an older response that
	 * lands after a newer one (e.g. a refresh started before a leave) is
	 * dropped so it cannot restore a membership that no longer exists. A
	 * pushed account update bumps the sequence too (see above).
	 */
	const loadProfile = useCallback(async (): Promise<boolean> => {
		if (!client) return false;
		const seq = ++profileRequestSeq.current;
		try {
			const body = await client.account.getProfile();
			if (seq !== profileRequestSeq.current) return true;
			setProfile(body);
			return true;
		} catch (e) {
			if (seq !== profileRequestSeq.current) return false;
			setSectionError(errMsg(e));
			return false;
		}
	}, [client]);

	/** Fetches the list of API keys owned by the current user. */
	const loadKeys = useCallback(async () => {
		if (!client) return;
		try {
			const keys = await client.account.listKeys();
			setKeys(keys);
		} catch (e) {
			setSectionError(errMsg(e));
		}
	}, [client]);

	/** Fetches the organization detail. */
	const loadOrg = useCallback(async () => {
		if (!client || !orgId) return;
		try {
			const body = await client.account.getOrg(orgId);
			setOrg(body);
		} catch (e) {
			setSectionError(errMsg(e));
		}
	}, [client, orgId]);

	/** Fetches the flat list of organization members. */
	const loadMembers = useCallback(async () => {
		if (!client || !orgId) return;
		try {
			const members = await client.account.listMembers(orgId);
			setMembers(members);
		} catch (e) {
			setSectionError(errMsg(e));
		}
	}, [client, orgId]);

	/** Fetches the flat list of teams in the organization. */
	const loadTeams = useCallback(async () => {
		if (!client || !orgId) return;
		try {
			const teams = await client.account.listTeams(orgId);
			setTeams(teams);
		} catch (e) {
			setSectionError(errMsg(e));
		}
	}, [client, orgId]);

	/**
	 * Fetches full detail (including member list) for a specific team.
	 * @param teamId - The unique identifier of the team to load.
	 */
	const loadTeamDetail = useCallback(
		async (teamId: string) => {
			if (!client || !orgId) return;
			try {
				const body = await client.account.getTeamDetail(orgId, teamId);
				setTeamDetail(body);
			} catch (e) {
				setSectionError(errMsg(e));
			}
		},
		[client, orgId]
	);

	// ── Load billing data ───────────────────────────────────────────────────

	/** Fetches all billing data in one shot: subscriptions, balance, plans, transactions, usage. */
	const loadBilling = useCallback(async () => {
		// Every load, even one with nothing to fetch, retires the loads before it.
		const generation = billingLoads.current.begin();
		if (!client || !orgId) {
			setBillingLoading(false);
			return;
		}
		setBillingError(null);
		// Served by publication reports the current UTC month (mockup 4.3).
		const period = monthPeriod(new Date());
		try {
			const [details, balance, plans, tx, byUser, byTeam, byPublication] = await Promise.all([
				// The subscriptions error is held, not set, until this load is known to be current.
				client.billing.getDetails(orgId).then(
					(subs) => ({ subs, error: null as string | null }),
					(err: unknown) => ({ subs: [] as BillingDetail[], error: (err instanceof Error && err.message ? err.message : 'Failed to load subscriptions') as string | null })
				),
				client.billing.getCreditBalance(orgId).catch(() => null),
				// A failed read is an error, never "no packs on sale" (billingLoad.settleProductPrices).
				settleProductPrices<any>(client.billing.getProductPrices(PLATFORM_APP_ID)),
				client.billing.getTransactions(orgId, { page: 1, pageSize: 20 }).catch(() => null),
				client.billing.getUsageByUser(orgId).catch(() => [] as UsageRollup[]),
				client.billing.getUsageByTeam(orgId).catch(() => [] as UsageRollup[]),
				// A failed read is an error, never an empty month (billingLoad.settlePublicationUsage).
				settlePublicationUsage(client.billing.getUsageByPublication(orgId, { since: period.since, until: period.until })),
			]);
			// A newer load began meanwhile: its results win, these are dropped.
			if (!billingLoads.current.isCurrent(generation)) return;
			if (details.error) setBillingError(details.error);
			setSubscriptions(details.subs);
			setCreditBalance(balance);
			setAllPlans(plans.plans);
			setPricesError(plans.error);
			setTransactions(tx);
			setUsageByUser(byUser);
			setUsageByTeam(byTeam);
			setUsageByPublication(byPublication.usage);
			setPublicationError(byPublication.error);
			setPublicationPeriod(period.label);
		} finally {
			// Only the newest load clears the loading flags; an older one finishing
			// first must not end the spinner of the load still in flight.
			if (billingLoads.current.isCurrent(generation)) {
				setBillingLoading(false);
				setDashboardLoading(false);
			}
		}
	}, [client, orgId]);

	/** Fetches just the transactions page (legacy pagination callback). */
	const handleTransactionPage = useCallback(
		async (page: number) => {
			if (!client || !orgId) return;
			const tx = await client.billing.getTransactions(orgId, { page, pageSize: 20 }).catch(() => null);
			if (tx) {
				setTransactions(tx);
			}
		},
		[client, orgId]
	);

	/**
	 * Direct ledger query for the transaction log grid: the grid's full
	 * list-convention request — page, size, sorters, header-filter values,
	 * search — forwards to the server verbatim, so filtering / sorting /
	 * search work against the WHOLE ledger, not just the loaded page. A
	 * failure resolves null and the grid keeps its prior rows.
	 */
	const fetchTransactions = useCallback(
		async (reqst: IDataGridPageRequest): Promise<TransactionsResult | null> => {
			if (!client || !orgId) return null;
			return client.billing.getTransactions(orgId, {
				page: reqst.page,
				pageSize: reqst.size,
				sort: reqst.sort,
				filters: reqst.filters,
				search: reqst.search,
			}).catch(() => null);
		},
		[client, orgId]
	);

	/**
	 * Org-scoped distinct ledger values for the transaction grid's enum
	 * checklists (Type / Resource). A failure surfaces as an empty checklist.
	 */
	const fetchTransactionDistinct = useCallback(
		async (field: string): Promise<(string | number | boolean)[]> => {
			if (!client || !orgId) return [];
			return client.billing.getTransactionDistinct(orgId, field).catch(() => []);
		},
		[client, orgId]
	);

	/**
	 * The on-demand billing reads the Billing and Earnings panes make (token
	 * lots, usage by day and by month, history, earnings, payouts), bound to
	 * this client and org, each through its typed `client.billing` method.
	 * Undefined until connected, so the pane
	 * asks for nothing it cannot be answered. A failed read rejects and the
	 * card that asked shows it.
	 */
	const billingReads = useMemo<IBillingReads | undefined>(() => {
		if (!client || !orgId) return undefined;
		const billing = client.billing;
		return {
			lots: (resource) => billing.getLots(orgId, resource),
			usageDay: (day, groupBy) => billing.getUsageDay(orgId, day, groupBy),
			usageDays: (since, until) => billing.getUsageDays(orgId, since, until),
			// The SDK answers the rows alone; the pane reads them as a reply.
			usageMonth: async (from, to, groupBy) => ({ rows: (await billing.getUsageMonth(orgId, from, to, groupBy)).map((row) => ({ ...row, period: row.period ?? 0 })) }),
			history: (cursor, limit) => billing.getHistory(orgId, { ...(cursor ? { cursor } : {}), ...(limit ? { limit } : {}) }),
			earnings: (from, to) => billing.getEarnings(orgId, from, to),
			payouts: () => billing.getPayouts(orgId),
		};
	}, [client, orgId]);

	/** Purchase a top-up pack: by the card on file, or on Stripe's Checkout page when there is none (purchaseTopupPack). */
	const handlePurchaseTopup = useCallback(
		async (plan: any) => {
			if (!client || !orgId) throw new Error('Not connected');
			const result = await purchaseTopupPack(client, orgId, plan.stripePriceId, subscriptions.length > 0);
			if (result.status === 'succeeded') {
				// Re-fetch billing data to reflect the new balance
				loadBilling();
			}
			return result;
		},
		[client, orgId, loadBilling, subscriptions.length]
	);

	/** Upgrade or downgrade an existing subscription to a new plan. */
	const handleUpgradeSubscription = useCallback(
		async (appId: string, newPriceId: string) => {
			if (!client || !orgId) throw new Error('Not connected');
			await client.billing.upgradeSubscription(orgId, appId, newPriceId);
			// Re-fetch billing data to reflect the updated subscription
			loadBilling();
		},
		[client, orgId, loadBilling]
	);

	// ── Load data upfront on connect ─────────────────────────────────────────
	// Classic view loads EVERYTHING (tab badges need the counts); an embedded
	// pane has no badges, so it loads only what it renders.
	useEffect(() => {
		if (!client) return;
		if (embeddedSection === 'profile') {
			loadProfile();
			loadOrg();
			loadMembers();
			loadTeams();
			return;
		}
		if (embeddedSection === 'billing') {
			loadProfile();
			loadBilling();
			return;
		}
		if (embeddedSection === 'api-keys') {
			loadProfile();
			loadKeys();
			loadTeams();
			return;
		}
		loadProfile();
		loadKeys();
		loadOrg();
		loadMembers();
		loadTeams();
		loadBilling();
	}, [client, orgId, embeddedSection]);

	// ── Subscribe to billing events when billing tab is active ──────────────
	useEffect(() => {
		if (!client || section !== 'billing') return;
		// Subscribe to billing ledger events via the wildcard monitor (the
		// realm client forwards monitors to the root broker, which refcounts
		// across realms; only edges reach the engine).
		client.addMonitor({ token: '*' }, ['billing']).catch(() => {});
		// Listen for billing update events via ConnectionManager and re-fetch
		const unsub = ConnectionManager.getInstance().on('shell:event', ({ event }: any) => {
			if (event?.event === 'apaext_billing_update') {
				loadBilling();
			}
		});
		return () => {
			client.removeMonitor({ token: '*' }, ['billing']).catch(() => {});
			unsub();
		};
	}, [section, client]);

	// ── Reload current section on refresh signal ─────────────────────────────
	useEffect(() => {
		if (!reloadCounter || !client) return;
		setSectionError(null);
		if (section === 'profile') {
			loadProfile();
			// The embedded Profile pane renders org, member, and team data
			// too (see the upfront loader) — keep them fresh as well.
			if (embeddedSection === 'profile') {
				loadOrg();
				loadMembers();
				loadTeams();
			}
		} else if (section === 'billing') loadBilling();
		else if (section === 'api-keys') {
			loadProfile();
			loadKeys();
		} else if (section === 'organization') loadOrg();
		else if (section === 'members') {
			loadOrg();
			loadMembers();
		} else if (section === 'teams') {
			loadOrg();
			loadTeams();
		}
	}, [reloadCounter]);

	// ── Load team detail when a team is selected or data changes ────────────
	useEffect(() => {
		if (!activeTeamId || !client) return;
		loadTeamDetail(activeTeamId);
		loadMembers();
	}, [activeTeamId, client, reloadCounter]);

	// ── Callbacks ────────────────────────────────────────────────────────────

	/** Persists updated profile fields. */
	const handleSaveProfile = useCallback(
		async (fields: ProfileUpdate) => {
			if (!client) return;
			await client.account.updateProfile(fields);
			// Server pushes an updated ConnectResult via shell:accountUpdate
		},
		[client]
	);

	/** Persists the user's team order in the active org (B39): the `@team`
	 *  resolution order, home team first. The server pushes the stored order
	 *  back through shell:accountUpdate; the save also reads it back itself,
	 *  which supersedes any profile fetch that was underway at the drop, so
	 *  an older response cannot land after the save and show the old order. */
	const handleSetTeamOrder = useCallback(
		async (order: string[]) => {
			// Throw (not return): the card keeps the dropped order until the
			// server answers, so a silent no-op would leave it stuck.
			if (!client) throw new Error('Not connected');
			await client.account.setTeamOrder(order);
			await loadProfile();
		},
		[client, loadProfile]
	);

	/** Switches the user's active organization. The guard runs FIRST — a
	 *  dirty settings draft must be confirmed-and-discarded before the switch
	 *  commits (a workspace-A draft must never save into workspace B). */
	const handleSetDefaultOrg = useCallback(
		async (orgId: string) => {
			if (!client) return;
			if (confirmWorkspaceSwitch && !confirmWorkspaceSwitch()) return;
			// The switch started HERE (the Profile picker), so after the rescope
			// the shell should land back on the Profile section — in
			// sessionStorage (not state) because the rescope remounts this whole
			// tree, and its reload FALLBACK replaces the page outright. A
			// push-initiated switch from another tab sets no flag and lands on
			// the workbench as before. Key literal = OverlayManager's
			// WORKSPACE_SWITCH_LAND_KEY (importing it would cycle:
			// OverlayManager → SettingsProvider → AccountProvider).
			try { window.sessionStorage.setItem('rr:workspace-switch-land', '1'); } catch { /* storage unavailable — land on the workbench */ }
			try {
				await client.account.setDefaultOrg(orgId);
			} catch (err) {
				// A failed switch must not leave the landing flag armed — the
				// next unrelated mount would open Settings at Profile.
				try { window.sessionStorage.removeItem('rr:workspace-switch-land'); } catch { /* ignore */ }
				throw err;
			}
		},
		[client, confirmWorkspaceSwitch]
	);

	/** Renames ANY workspace the user administers (manage-workspaces drawer).
	 *  Re-fetches the profile so the memberships list reflects the new name. */
	const handleRenameWorkspace = useCallback(
		async (targetOrgId: string, name: string) => {
			if (!client) return;
			await client.account.updateOrgName(targetOrgId, name);
			if (targetOrgId === orgId) setOrg((c) => (c ? { ...c, name } : c));
			await loadProfile();
		},
		[client, orgId, loadProfile]
	);

	/** Creates a new workspace. The server makes the caller its admin, switches
	 *  their default org, and pushes `apaext_org_changed` — the shell's rescope
	 *  path takes over from there, so the only client work is the landing flag
	 *  (the switch started here, so land back on Profile). */
	const handleCreateWorkspace = useCallback(
		async (name: string) => {
			if (!client) return;
			// Same literal as OverlayManager's WORKSPACE_SWITCH_LAND_KEY (an
			// import would cycle; see handleSetDefaultOrg).
			try { window.sessionStorage.setItem('rr:workspace-switch-land', '1'); } catch { /* storage unavailable — land on the workbench */ }
			try {
				await client.account.createOrg(name);
			} catch (err) {
				// The switch never happened — don't leave a stale landing flag
				// to hijack the NEXT unrelated mount of the settings overlay.
				try { window.sessionStorage.removeItem('rr:workspace-switch-land'); } catch { /* ignore */ }
				throw err;
			}
		},
		[client]
	);

	/** Leaves a workspace. Leaving the CURRENT one makes the server re-point
	 *  the default and push `apaext_org_changed` (the rescope takes over);
	 *  leaving another just needs the memberships list re-read. The leave has
	 *  already succeeded by then: a failed re-read is reported as such, never
	 *  as a failed leave. */
	const handleLeaveWorkspace = useCallback(
		async (targetOrgId: string) => {
			if (!client) return;
			const leavingCurrent = targetOrgId === authUser?.organization?.id;
			if (leavingCurrent) {
				try { window.sessionStorage.setItem('rr:workspace-switch-land', '1'); } catch { /* storage unavailable */ }
			}
			try {
				await client.account.leaveOrg(targetOrgId);
			} catch (err) {
				if (leavingCurrent) {
					try { window.sessionStorage.removeItem('rr:workspace-switch-land'); } catch { /* ignore */ }
				}
				throw err;
			}
			if (!leavingCurrent && !(await loadProfile())) {
				throw new Error('You left the workspace, but the workspace list could not be refreshed. Reload the page.');
			}
		},
		[client, authUser, loadProfile]
	);

	/** Dry-run for the delete confirm dialog: member count + billing blocker. */
	const handleDeleteWorkspacePrecheck = useCallback(
		async (targetOrgId: string) => {
			if (!client) throw new Error('Not connected');
			return client.account.deleteOrgPrecheck(targetOrgId);
		},
		[client]
	);

	/** Deletes a workspace (admin-gated, destroys its data for all members).
	 *  Same landing split as leave: current org → rescope path; another org →
	 *  memberships re-read. */
	const handleDeleteWorkspace = useCallback(
		async (targetOrgId: string) => {
			if (!client) return;
			const deletingCurrent = targetOrgId === authUser?.organization?.id;
			if (deletingCurrent) {
				try { window.sessionStorage.setItem('rr:workspace-switch-land', '1'); } catch { /* storage unavailable */ }
			}
			try {
				await client.account.deleteOrg(targetOrgId);
			} catch (err) {
				if (deletingCurrent) {
					try { window.sessionStorage.removeItem('rr:workspace-switch-land'); } catch { /* ignore */ }
				}
				throw err;
			}
			if (!deletingCurrent) await loadProfile();
		},
		[client, authUser, loadProfile]
	);

	/** Deletes the user account. */
	const handleDeleteAccount = useCallback(async () => {
		if (!client) return;
		await client.account.deleteAccount();
	}, [client]);

	/** Persists an updated organization name. */
	const handleSaveOrgName = useCallback(
		async (name: string) => {
			if (!client || !orgId) return;
			await client.account.updateOrgName(orgId, name);
			// Optimistically update the in-memory org record
			setOrg((c) => (c ? { ...c, name } : c));
		},
		[client, orgId]
	);

	/** Creates a new API key and returns the raw key string. */
	const handleCreateKey = useCallback(
		async (params: { name: string; permissions: string[]; expiresAt?: string; teamId?: string; endpoints?: string[] }) => {
			if (!client) throw new Error('Not connected');
			// Forward the full params (incl. teamId) so a team-scoped key is created
			// team-scoped rather than silently falling back to org-wide.
			const { key } = await client.account.createKey(params);
			await loadKeys();
			return { key };
		},
		[client, loadKeys]
	);

	/** Revokes an API key by ID. */
	const handleRevokeKey = useCallback(
		async (keyId: string) => {
			if (!client) return;
			await client.account.revokeKey(keyId);
			await loadKeys();
		},
		[client, loadKeys]
	);

	/** Sends an invitation to a new organization member. */
	const handleInviteMember = useCallback(
		async (params: { email: string; givenName: string; familyName: string; role: string; teamAssignments?: Array<{ teamId: string; permissions: string[] }>; devTeamId?: string }) => {
			if (!client || !orgId) return;
			await client.account.inviteMember(orgId, params);
			await loadMembers();
		},
		[client, orgId, loadMembers]
	);

	/** Updates an organization member's role. */
	const handleUpdateMemberRole = useCallback(
		async (userId: string, role: string) => {
			if (!client || !orgId) return;
			await client.account.updateMemberRole(orgId, userId, role);
			await loadMembers();
		},
		[client, orgId, loadMembers]
	);

	/** Removes an organization member. */
	const handleRemoveMember = useCallback(
		async (userId: string) => {
			if (!client || !orgId) return;
			await client.account.removeMember(orgId, userId);
			await loadMembers();
		},
		[client, orgId, loadMembers]
	);

	/** Resends the initialization email for a pending member. */
	const handleResendInvite = useCallback(
		async (userId: string) => {
			if (!client || !orgId) return;
			await client.account.resendInvite(orgId, userId);
		},
		[client, orgId]
	);

	/** Creates a new team. */
	const handleCreateTeam = useCallback(
		async (name: string) => {
			if (!client || !orgId) return;
			await client.account.createTeam(orgId, name);
			await loadTeams();
		},
		[client, orgId, loadTeams]
	);

	/** Deletes a team. */
	const handleDeleteTeam = useCallback(
		async (teamId: string) => {
			if (!client || !orgId) return;
			await client.account.deleteTeam(orgId, teamId);
			setActiveTeamId(null);
			await Promise.all([loadTeams(), loadMembers()]);
		},
		[client, orgId, loadTeams, loadMembers]
	);

	/** Adds a member to a team with specified permissions. */
	const handleAddTeamMember = useCallback(
		async (params: { teamId: string; userId: string; permissions: string[] }) => {
			if (!client || !orgId) return;
			await client.account.addTeamMember(orgId, params);
			await Promise.all([loadTeamDetail(params.teamId), loadMembers()]);
		},
		[client, orgId, loadTeamDetail, loadMembers]
	);

	/** Updates a team member's permissions. */
	const handleEditTeamMemberPerms = useCallback(
		async (params: { teamId: string; userId: string; permissions: string[] }) => {
			if (!client || !orgId) return;
			await client.account.updateTeamMemberPerms(orgId, params);
			await loadTeamDetail(params.teamId);
		},
		[client, orgId, loadTeamDetail]
	);

	/** Removes a member from a team. */
	const handleRemoveTeamMember = useCallback(
		async (params: { teamId: string; userId: string }) => {
			if (!client || !orgId) return;
			await client.account.removeTeamMember(orgId, params);
			await Promise.all([loadTeamDetail(params.teamId), loadMembers()]);
		},
		[client, orgId, loadTeamDetail, loadMembers]
	);

	/** Requests loading of full detail for a specific team. */
	const handleLoadTeamDetail = useCallback(
		(teamId: string) => {
			loadTeamDetail(teamId);
			loadMembers();
		},
		[loadTeamDetail, loadMembers]
	);

	// ── Billing callbacks ────────────────────────────────────────────────────

	/**
	 * Cancels a subscription and re-fetches the updated list.
	 * @param appId - The app whose subscription to cancel.
	 */
	const handleCancelSubscription = useCallback(
		async (appId: string) => {
			if (!client || !orgId) return;
			await client.billing.cancelSubscription(orgId, appId);
			const updated = await client.billing.getDetails(orgId);
			setSubscriptions(updated);
		},
		[client, orgId]
	);

	/** Opens the Stripe customer portal for payment method management.
	 *  The return URL is HOST POLICY (`host.stripeReturnUrl`), and the open
	 *  itself is a host op — a webview realm cannot reach the real browser. */
	const handleOpenPortal = useCallback(async () => {
		if (!client || !orgId) return;
		const cm = ConnectionManager.getInstance();
		const { url: returnUrl } = await cm.request('host.stripeReturnUrl', {}) as { url: string };
		const { url } = await client.billing.createPortalSession(orgId, returnUrl);
		await cm.request('host.openExternal', { url });
	}, [client, orgId]);

	// ── Render ──────────────────────────────────────────────────────────────
	return (
		<div style={accountStyles.root}>
			<AccountView
				isConnected={isConnected}
				sectionError={sectionError}
				profile={profile}
				authUser={authUser}
				keys={keys}
				org={org}
				members={members}
				teams={teams}
				teamDetail={teamDetail}
				subscriptions={subscriptions}
				billingLoading={billingLoading}
				billingError={billingError}
				creditBalance={creditBalance}
				apps={appManifest}
				onCancelSubscription={handleCancelSubscription}
				onOpenPortal={handleOpenPortal}
				onSubscribe={onSubscribe}
				transactions={transactions}
				usageByUser={usageByUser}
				usageByTeam={usageByTeam}
				usageByPublication={usageByPublication}
				publicationPeriod={publicationPeriod}
				publicationError={publicationError}
				activeTasks={[]}
				topupPlans={allPlans.filter((p: any) => p.metadata?.kind === 'topup').map((p: any) => ({ id: p.id, stripePriceId: p.stripePriceId, nickname: p.nickname, amountCents: p.amountCents, metadata: p.metadata }))}
				allPlans={allPlans}
				onPurchaseTopup={handlePurchaseTopup}
				pricesError={pricesError}
				onRetryPrices={loadBilling}
				onUpgradeSubscription={handleUpgradeSubscription}
				dashboardLoading={dashboardLoading}
				onTransactionPage={handleTransactionPage}
				fetchTransactions={fetchTransactions}
				fetchTransactionDistinct={fetchTransactionDistinct}
				{...(billingReads ? { billingReads } : {})}
				section={section}
				onSectionChange={setSection}
				activeTeamId={activeTeamId}
				onActiveTeamIdChange={setActiveTeamId}
				{...(embeddedSection !== undefined ? { embeddedSection } : {})}
				{...(onNavigateSection !== undefined ? { onNavigateSection } : {})}
				onRenameWorkspace={handleRenameWorkspace}
				onCreateWorkspace={handleCreateWorkspace}
				onLeaveWorkspace={handleLeaveWorkspace}
				onDeleteWorkspace={handleDeleteWorkspace}
				onDeleteWorkspacePrecheck={handleDeleteWorkspacePrecheck}
				onSaveProfile={handleSaveProfile}
				onSetTeamOrder={handleSetTeamOrder}
				onSetDefaultOrg={handleSetDefaultOrg}
				onLogout={() => logout?.()}
				onDeleteAccount={handleDeleteAccount}
				onSaveOrgName={handleSaveOrgName}
				onCreateKey={handleCreateKey}
				onRevokeKey={handleRevokeKey}
				onInviteMember={handleInviteMember}
				onUpdateMemberRole={handleUpdateMemberRole}
				onRemoveMember={handleRemoveMember}
				onResendInvite={handleResendInvite}
				onCreateTeam={handleCreateTeam}
				onDeleteTeam={handleDeleteTeam}
				onAddTeamMember={handleAddTeamMember}
				onEditTeamMemberPerms={handleEditTeamMemberPerms}
				onRemoveTeamMember={handleRemoveTeamMember}
				onLoadTeamDetail={handleLoadTeamDetail}
			/>
		</div>
	);
};

export default AccountProvider;
