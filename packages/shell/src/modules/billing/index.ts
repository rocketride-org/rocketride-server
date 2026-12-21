// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Billing module — subscription management, compute credits, and Stripe API.
 *
 * Exports the pure BillingView component (props-in, callbacks-out),
 * the billingApi DAP wrappers, and all related types.
 */

// ── Sub-components ──────────────────────────────────────────────────────────
export { CreditsPanel } from './components/CreditsPanel';
export type { CreditsPanelProps } from './components/CreditsPanel';
export { BillingDashboard } from './components/BillingDashboard';
export type { BillingDashboardProps, ActiveTask, TopupPlan } from './components/BillingDashboard';
export { TopUpModal } from './components/TopUpModal';
export type { TopUpModalProps } from './components/TopUpModal';
export { UpgradeModal } from './components/UpgradeModal';
export type { UpgradeModalProps } from './components/UpgradeModal';
export { PlanTokensCard } from './components/PlanTokensCard';
export { PLATFORM_APP_ID, PLATFORM_APP_NAME, holdsPlatformPlan, isPlatformAppId } from './platform';
export type { PlanAllowance, PlatformPlan } from './platform';
export type { PlanTokensCardProps } from './components/PlanTokensCard';

// ── Types ───────────────────────────────────────────────────────────────────
export type { AppPrice, BillingDetail, StripePlan, CreditBalance, CreditPack, LedgerTransaction, PublicationUsage, TransactionsResult, UsageRollup } from './types';
