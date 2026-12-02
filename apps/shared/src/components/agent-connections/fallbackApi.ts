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
// AGENT CONNECTIONS — the server first, the stand-in where it has nothing
// =============================================================================
//
// The hosts' composition while the server is being built: each operation goes
// to the server's seam; one that throws NotAvailableYetError is answered by
// the stand-in instead. Any other error is the server's answer and stands.
// As server operations land, the stand-in simply stops being reached.
// =============================================================================

import { isNotAvailableYet } from './api';
import type { AgentConnectionsApi } from './api';

/**
 * Composes the server's seam with the stand-in.
 *
 * @param primary - The seam over the server.
 * @param standIn - The in-memory stand-in.
 * @returns A seam that asks the server first.
 */
export function withStandIn(primary: AgentConnectionsApi, standIn: AgentConnectionsApi): AgentConnectionsApi {
	/**
	 * One operation: the server's answer, or the stand-in's when the server has none.
	 *
	 * @param primaryCall - The call on the server's seam.
	 * @param standInCall - The same call on the stand-in.
	 * @returns The answer.
	 */
	async function either<T>(primaryCall: () => Promise<T>, standInCall: () => Promise<T>): Promise<T> {
		try {
			return await primaryCall();
		} catch (caught) {
			// Only a missing operation falls through; a refusal is the answer
			if (isNotAvailableYet(caught)) return standInCall();
			throw caught;
		}
	}

	return {
		context: () => either(() => primary.context(), () => standIn.context()),
		connectionTypes: () => either(() => primary.connectionTypes(), () => standIn.connectionTypes()),
		listAgents: () => either(() => primary.listAgents(), () => standIn.listAgents()),
		setNodeChoices: (agentKey, nodeId, changes) => either(() => primary.setNodeChoices(agentKey, nodeId, changes), () => standIn.setNodeChoices(agentKey, nodeId, changes)),
		listConnections: () => either(() => primary.listConnections(), () => standIn.listConnections()),
		createConnection: (input) => either(() => primary.createConnection(input), () => standIn.createConnection(input)),
		updateConnection: (connectionId, changes) => either(() => primary.updateConnection(connectionId, changes), () => standIn.updateConnection(connectionId, changes)),
		deleteConnection: (connectionId) => either(() => primary.deleteConnection(connectionId), () => standIn.deleteConnection(connectionId)),
		testConnection: (target) => either(() => primary.testConnection(target), () => standIn.testConnection(target)),
		allowAccess: (connectionId, scopes) => either(() => primary.allowAccess(connectionId, scopes), () => standIn.allowAccess(connectionId, scopes)),
	};
}
