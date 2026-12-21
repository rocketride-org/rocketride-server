/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Consent API namespace for the RocketRide TypeScript SDK.
 *
 * Before a run hands a connection to an agent another organization published,
 * or to a node that is not a platform node, the connection's owner allows it.
 * A start that needs it is refused with `TASK_AUTH_REQUIRED` carrying the
 * question (`DAPException.consent`). The person answers for their own
 * connections, an admin for a team's or the workspace's; a member asks the
 * admins instead. Every method sends one subcommand of the `rrext_consent`
 * command, for the caller.
 */

import type { RocketRideClient } from './client.js';
import type { ConsentAnswerParams, ConsentAnswerResult, ConsentListing, ConsentQuestion, ConsentRequestParams, ConsentRequestResult, ConsentRevokeResult, ConsentUseAnswer } from './types/consent.js';

/**
 * Typed wrapper around the `rrext_consent` DAP command and its subcommands.
 *
 * Accessed via `client.consent`, not instantiated directly.
 */
export class ConsentApi {
	/** @param client - The parent RocketRideClient that owns this namespace. */
	constructor(private client: RocketRideClient) {}

	/**
	 * An answer's arguments from a question: its subject, and each use the
	 * person may answer for that is not allowed yet, as the question listed it.
	 *
	 * @param question - The question a refusal carried.
	 * @returns The subject and the uses, for {@link answer}.
	 */
	static answerFor(question: ConsentQuestion): ConsentAnswerParams {
		const uses: ConsentUseAnswer[] = [];
		for (const use of question.uses) {
			if (!use.answerable || use.granted) continue;
			const answer: ConsentUseAnswer = { type: use.type, name: use.name, connectionId: use.connectionId, settings: use.settings, node: use.node };
			for (const key of ['title', 'label', 'provider', 'pipe', 'nodeSha256'] as const) {
				if (use[key] !== undefined) answer[key] = use[key];
			}
			if (use.nodeVersion !== undefined) answer.nodeVersion = use.nodeVersion;
			answer.platformNode = use.platformNode;
			uses.push(answer);
		}
		return { subject: question.subject, uses };
	}

	/**
	 * Allows uses: each whose connection the person may change (their own; a
	 * team's or the workspace's as its admin), for this agent (`subject`) or
	 * for every agent of its publisher (`publisher`, platform nodes only). The
	 * others are refused, each named.
	 *
	 * @param params - The subject and the uses, as the question gave them, and the scope.
	 * @returns The grants written, one per owner, and the uses refused.
	 */
	async answer(params: ConsentAnswerParams): Promise<ConsentAnswerResult> {
		const { subject, uses, scope = 'subject' } = params;
		const body = await this.client.call<Partial<ConsentAnswerResult>>('rrext_consent', { subcommand: 'answer', subject, scope, uses });
		return { grants: body.grants ?? [], refused: body.refused ?? [] };
	}

	/**
	 * Asks the admins: for each use whose connection is a team's or the
	 * workspace's that the person may not change, a request that waits in
	 * that level's admins' {@link list}. The others are refused, each named.
	 * Asking again for the same use refreshes the request that waits; a
	 * start asked again says it waits (`ConsentUse.requested`).
	 *
	 * @param params - The subject and the uses, as the question gave them.
	 * @returns The waiting requests written, one per owner, and the uses refused.
	 */
	async request(params: ConsentRequestParams): Promise<ConsentRequestResult> {
		const { subject, uses } = params;
		const body = await this.client.call<Partial<ConsentRequestResult>>('rrext_consent', { subcommand: 'request', subject, uses });
		return { requests: body.requests ?? [], refused: body.refused ?? [] };
	}

	/**
	 * The grants the person may revoke (their own; a team's or the
	 * workspace's they administer) and the waiting requests they may answer.
	 *
	 * @returns Both, each the newest change first.
	 */
	async list(): Promise<ConsentListing> {
		const body = await this.client.call<Partial<ConsentListing>>('rrext_consent', { subcommand: 'list' });
		return { grants: body.grants ?? [], requests: body.requests ?? [] };
	}

	/**
	 * Revokes a grant. The live runs that rested on it end, in every server
	 * process (their listeners hear the run end with reason `consent revoked`),
	 * and the next start it covered asks again. A run another grant still
	 * covers goes on.
	 *
	 * @param id - The grant's id, from {@link list}.
	 * @returns The grant revoked, and `ended`: how many of its live runs the server process that took the revoke ended.
	 */
	async revoke(id: string): Promise<ConsentRevokeResult> {
		return this.client.call<ConsentRevokeResult>('rrext_consent', { subcommand: 'revoke', id });
	}

	/**
	 * Refuses a waiting request: it goes, and nothing is allowed. Nothing ran
	 * on a request, so no run ends.
	 *
	 * @param id - The request's id, from {@link list}.
	 */
	async refuse(id: string): Promise<void> {
		await this.client.call('rrext_consent', { subcommand: 'refuse', id });
	}
}
