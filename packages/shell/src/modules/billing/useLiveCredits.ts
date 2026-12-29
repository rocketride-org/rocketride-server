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
 * useLiveCredits: the org's balances, kept current while the page is open.
 * The sign-in reply carries the balances once; the server then tells the org
 * of every credit and debit (`apaext_billing_update`), and each one has the
 * balances read again. Without this the Desktop's plan box showed the
 * balance of the sign-in until the page was reloaded.
 */

import { useEffect, useRef, useState } from 'react';
import { ConnectionManager } from '../../connection/connection';
import type { CreditBalance } from './types';

/** The server's event for a credit or debit of the org. */
export const BILLING_UPDATE_EVENT = 'apaext_billing_update';

/** The part of the client the balances are followed through. */
export interface ICreditsClient {
	/** Subscribes to an event type. */
	addMonitor: (key: { token: string }, types: string[]) => Promise<void>;
	/** Gives the subscription up. */
	removeMonitor: (key: { token: string }, types: string[]) => Promise<void>;
	/** The billing reads. */
	billing: { getCreditBalance: (orgId: string) => Promise<CreditBalance> };
}

/**
 * One read at a time, however many times it is asked for: a request made
 * while a read is out is answered by one more read after it, so a burst of
 * debits costs two reads, not one each, and the last read is never older
 * than the last request.
 *
 * @param read - The read.
 * @returns The function that asks for a read.
 */
export function oneAtATime(read: () => Promise<void>): () => void {
	let reading = false;
	let again = false;
	return () => {
		if (reading) {
			again = true;
			return;
		}
		reading = true;
		void (async () => {
			try {
				do {
					again = false;
					await read();
				} while (again);
			} finally {
				reading = false;
			}
		})();
	};
}

/**
 * One read of the balances, with the sign-in reply it began under. The reply
 * is taken before the read goes out: a reply that arrives while the read is
 * out is newer than what the read brings back, and must not be taken for the
 * one the read followed.
 *
 * @param reply - The newest sign-in reply's balances, as a ref.
 * @param read - The read.
 * @returns The balances read, and the reply they are newer than.
 */
export async function readUnder<T, B>(reply: { readonly current: T }, read: () => Promise<B>): Promise<{ since: T; balance: B }> {
	const since = reply.current;
	return { since, balance: await read() };
}

/**
 * Subscribes to the org's billing events, best effort as in the account
 * pages: without the subscription the balances are read once, when it was
 * refused, and stand from then on.
 *
 * The client counts subscriptions, and one it refused holds no count. So the
 * subscription is given up only once it was taken, also when the page is
 * left before the server answered: giving up one that was refused would take
 * the count of another listener of the same events.
 *
 * @param client - The connected client.
 * @param answered - Called once the server answered the subscription, taken or refused.
 * @returns The function that gives the subscription up.
 */
export function followBilling(client: Pick<ICreditsClient, 'addMonitor' | 'removeMonitor'>, answered?: () => void): () => void {
	const taken = client.addMonitor({ token: '*' }, ['billing']).then(
		() => true,
		() => false
	);
	if (answered) void taken.then(() => answered());
	return () => {
		void taken.then((held) => (held ? client.removeMonitor({ token: '*' }, ['billing']).catch(() => {}) : undefined));
	};
}

/**
 * The org's balances: the sign-in reply's, then the ones read after each
 * credit or debit. A new sign-in reply (a reconnect, another org) is newer
 * than anything read before it and replaces it.
 *
 * @param client - The connected client, or null while there is none.
 * @param orgId - The org.
 * @param credits - The sign-in reply's balances, when it carries them.
 * @returns The newest balances known.
 */
export function useLiveCredits(client: ICreditsClient | null, orgId: string, credits: CreditBalance | null | undefined): CreditBalance | null | undefined {
	const [read, setRead] = useState<{ orgId: string; since: CreditBalance | null | undefined; balance: CreditBalance } | null>(null);
	// The sign-in reply a read is newer than
	const reply = useRef(credits);
	reply.current = credits;

	useEffect(() => {
		if (!client || !orgId) return undefined;
		let open = true;
		const refresh = oneAtATime(async () => {
			// A read queued behind one that was out when the page or the org was left is not sent
			if (!open) return;
			try {
				const { since, balance } = await readUnder(reply, () => client.billing.getCreditBalance(orgId));
				if (open) setRead({ orgId, since, balance });
			} catch {
				// The balances shown stand; the next credit or debit reads again
			}
		});
		const unsubscribe = ConnectionManager.getInstance().on('shell:event', ({ event }) => {
			if (event?.event === BILLING_UPDATE_EVENT) refresh();
		});
		// One read once the subscription is answered: the sign-in reply may be older than the balance (the plan
		// box drawn again after a credit or debit starts from that reply), and a credit or debit between the
		// reply and the subscription sent no event here. From then on each event reads again.
		const unfollow = followBilling(client, refresh);
		return () => {
			open = false;
			unsubscribe();
			unfollow();
		};
	}, [client, orgId]);

	return read && read.orgId === orgId && read.since === credits ? read.balance : credits;
}
