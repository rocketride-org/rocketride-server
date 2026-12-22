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
 * Whether the server will serve an app's bundle to this account.
 *
 * A `subscription` app is served only while the account's organization holds
 * an active or trialing subscription to it; the server answers every other
 * request for its bundle like a missing app. The shell therefore must not ask
 * for the bundle while the manifest says the app is not subscribed: it opens
 * checkout instead, and loads the app once the account push says it is
 * served. `free` and `paywall` apps are always served (a paywall app checks
 * its paid features itself), whatever a subscription row says.
 *
 * One of RocketRide's own dev tools (category `devTool`, published by
 * RocketRide) is the one exception: whatever its mode, the server serves it
 * on the cloud only to an org that holds a RocketRide platform plan, and says
 * `unsubscribed` to any other. It is withheld like a subscription app, but
 * what is sold is the platform plan, not the tool, so its checkout is the
 * platform app's (checkoutAppOf). Another publisher's app tagged `devTool`
 * is not one of them: it follows its own mode.
 */

import { isPlatformAppId, PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../modules/billing/platform';

/** The fields of a manifest entry this module reads. */
export interface ServedEntry {
	/** The app's id; its first part is its publisher's developer id. */
	id?: string;
	/** The app's monetization model: 'free' | 'paywall' | 'subscription'. */
	mode?: string;
	/** This account's relationship to the app, as the server stated it. */
	appStatus?: string;
	/** The app's manifest categories; 'devTool' marks a dev tool. */
	categories?: readonly string[];
}

/**
 * The statuses of a subscription app whose bundle the server withholds:
 * never subscribed, payment overdue, canceled, or a first payment not yet made.
 */
export const NOT_SERVED_STATUSES: readonly string[] = ['unsubscribed', 'past_due', 'canceled', 'incomplete'];

/**
 * Whether an entry is one of RocketRide's own dev tools: RocketRide published
 * it and its categories hold 'devTool', in any case (the category rule of
 * apps/shared's isDevToolEntry, tools/core/devToolCatalog, which the shell
 * cannot import). Only these need the platform plan.
 *
 * @param entry - The app's manifest entry.
 * @returns True when the entry is a RocketRide dev tool.
 */
function isDevTool(entry: ServedEntry): boolean {
	return isPlatformAppId(entry.id) && (entry.categories ?? []).some((c) => String(c).toLowerCase() === 'devtool');
}

/**
 * Whether an app's bundle is withheld from this account until it subscribes.
 *
 * A subscription app is withheld until the org subscribes to it; one of
 * RocketRide's dev tools, whatever its mode, until the org holds a platform
 * plan (the server then states it `free`).
 *
 * @param entry - The app's manifest entry, or undefined for an unknown app.
 * @returns True for a subscription app or a RocketRide dev tool whose status is one the server does not serve.
 */
export function awaitsSubscription(entry: ServedEntry | undefined): boolean {
	return !!entry && (entry.mode === 'subscription' || isDevTool(entry)) && NOT_SERVED_STATUSES.includes(entry.appStatus ?? '');
}

/**
 * The app whose checkout serves a withheld entry. A RocketRide dev tool is sold by the
 * platform plan, not by itself (it has no prices of its own), so its
 * checkout is the platform app's; any other app's is its own.
 *
 * @param entry - The withheld app's manifest entry.
 * @returns The platform app (id and name) for a RocketRide dev tool, else the entry itself.
 */
export function checkoutAppOf<T extends ServedEntry & { id: string; name: string }>(entry: T): T | { id: string; name: string } {
	return isDevTool(entry) ? { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME } : entry;
}

/**
 * Where the shell goes when the checkout of a withheld app is closed without
 * a purchase: back to the last app that was served, but only while it is
 * another app and is still served. The remembered app can be the withheld
 * one itself (it lost its subscription while open) or an app withheld since;
 * switching to either would land on a bundle the server does not send, with
 * the checkout already shown once. Home is always served.
 *
 * @param lastServed - The last active app that was served, or null for none.
 * @param activeAppId - The withheld app whose checkout was closed.
 * @param apps - The manifest entries, to see whether the remembered app is still served.
 * @returns The app id to switch to, or '$HOME'.
 */
export function checkoutFallback(lastServed: string | null, activeAppId: string, apps: readonly (ServedEntry & { id: string })[]): string {
	if (!lastServed || lastServed === activeAppId) return '$HOME';
	const entry = apps.find((app) => app.id === lastServed);
	// An app the manifest no longer has would land on home anyway.
	return entry && !awaitsSubscription(entry) ? lastServed : '$HOME';
}
