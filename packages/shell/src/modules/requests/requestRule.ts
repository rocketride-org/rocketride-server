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

/**
 * Request permission: when a member asks the workspace for a paid app.
 *
 * A paid app (mode `subscription`) reaches a member only once the workspace
 * subscribes AND shares it with one of the member's teams or the whole
 * workspace. Until then the member can ask for it; an admin answers in
 * Settings > Requests. Free and paywall apps keep their plain Add, and an
 * admin never asks: they subscribe.
 *
 * Requests run only where the server says so (`desktopLayout.push` on the
 * sign-in reply). Off, every screen keeps its usual Subscribe or Open.
 *
 * Pure: no client, no React. The screens read their wording from here.
 */

import type { AppRequestRecord } from 'rocketride';
import { awaitsSubscription } from '../../util/appServing';

// =============================================================================
// TYPES
// =============================================================================

/** The fields the rule reads. AppManifestEntry and the Desktop search entry both fit it as they are. */
export interface RequestEntry {
	/** The app's id. */
	id: string;
	/** The app's monetization model: 'free' | 'paywall' | 'subscription'. */
	mode?: string;
	/** This account's relationship to the app, as the server stated it. */
	appStatus?: string;
	/** Whether the app is on the person's Desktop already. */
	onDesktop?: boolean;
	/** The nearest audience the app reaches the person through: 'personal' | 'team' | 'org' | 'public'. */
	rung?: string;
}

/** The parts of the sign-in reply the rule reads. */
interface IRequestIdentity {
	organization?: { permissions?: readonly string[] } | null;
	desktopLayout?: { push?: boolean } | null;
}

// =============================================================================
// THE RULE
// =============================================================================

/**
 * Whether the signed-in person is an admin of their workspace.
 *
 * @param identity - The sign-in reply, if any.
 * @returns True when their organization grants 'org.admin'.
 */
export function isOrgAdminOf(identity: unknown): boolean {
	return (identity as IRequestIdentity | null | undefined)?.organization?.permissions?.includes('org.admin') ?? false;
}

/**
 * Whether this server takes app requests.
 *
 * @param identity - The sign-in reply, if any.
 * @returns True only when the reply's `desktopLayout.push` is true.
 */
export function requestsOn(identity: unknown): boolean {
	return (identity as IRequestIdentity | null | undefined)?.desktopLayout?.push === true;
}

/**
 * Whether a member must ask the workspace for an app rather than add it.
 *
 * @param entry - The app.
 * @param identity - The sign-in reply, if any.
 * @returns True for a paid app that does not reach this member.
 */
export function needsAppRequest(entry: RequestEntry, identity: unknown): boolean {
	// Off, signed out, or an admin: the usual Subscribe or Open
	if (!identity || !requestsOn(identity) || isOrgAdminOf(identity)) return false;

	// Free and paywall apps: plain Add
	if (entry.mode !== 'subscription') return false;

	// Not subscribed, or the plan lapsed
	if (awaitsSubscription(entry)) return true;
	if (entry.onDesktop) return false;

	// Subscribed, but not shared with any of their teams or the whole workspace
	return entry.rung !== 'team' && entry.rung !== 'org';
}

// =============================================================================
// WORDING
// =============================================================================

/** Short month names, fixed (a locale's own may write "Sept"). */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * A day as people read it in a list.
 *
 * @param iso - An ISO 8601 time.
 * @returns Day and short month in the viewer's zone, e.g. "20 Dec".
 */
export function dayOf(iso: string): string {
	const d = new Date(iso);
	return `${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

/**
 * The label of a member's open request.
 *
 * @param createdAt - When they asked.
 * @returns e.g. "Requested · 20 Dec".
 */
export function requestedLabel(createdAt: string): string {
	return `Requested · ${dayOf(createdAt)}`;
}

/**
 * A person's first name from their display name: its first word.
 *
 * @param displayName - The display name.
 * @returns The first word, or the whole name when it has none.
 */
export function firstNameOf(displayName: string): string {
	return displayName.trim().split(/\s+/)[0] || displayName;
}

/**
 * One request as an admin reads it in Settings > Requests.
 *
 * @param r - The request.
 * @returns e.g. "Alex asked · Team A · 20 Dec" (the asker's first name); without the team when it is gone.
 */
export function requestLine(r: AppRequestRecord): string {
	const parts = [`${r.givenName?.trim() || firstNameOf(r.displayName)} asked`];
	if (r.teamName) parts.push(r.teamName);
	parts.push(dayOf(r.createdAt));
	return parts.join(' · ');
}
