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
 */

/** The fields of a manifest entry this module reads. */
export interface ServedEntry {
	/** The app's monetization model: 'free' | 'paywall' | 'subscription'. */
	mode?: string;
	/** This account's relationship to the app, as the server stated it. */
	appStatus?: string;
}

/**
 * The statuses of a subscription app whose bundle the server withholds:
 * never subscribed, payment overdue, canceled, or a first payment not yet made.
 */
export const NOT_SERVED_STATUSES: readonly string[] = ['unsubscribed', 'past_due', 'canceled', 'incomplete'];

/**
 * Whether an app's bundle is withheld from this account until it subscribes.
 *
 * @param entry - The app's manifest entry, or undefined for an unknown app.
 * @returns True for a subscription app whose status is one the server does not serve.
 */
export function awaitsSubscription(entry: ServedEntry | undefined): boolean {
	return !!entry && entry.mode === 'subscription' && NOT_SERVED_STATUSES.includes(entry.appStatus ?? '');
}
