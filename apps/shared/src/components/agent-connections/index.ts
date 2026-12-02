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
// AGENT CONNECTIONS — Settings › Agent Connections, for both hosts
// =============================================================================
//
// A host registers the group once per realm (registerAgentConnectionsSettings);
// the seam (api.ts) is the server's command spec; the SDK adapter, the
// stand-in and their composition are the three implementations of it.
// =============================================================================

export { registerAgentConnectionsSettings, realmAgentConnectionsApi, agentConnectionsSource, AgentConnectionsPage, AGENT_CONNECTIONS_SOURCE_ID } from './AgentConnectionsSettings';
export { NotAvailableYetError, isNotAvailableYet } from './api';
export type { AgentConnectionsApi, IAgent, IAgentNode, IAgentConnectionsContext, IConnection, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput, INodeChoices, INodeChoiceChange, IConnectionTestResult, ConnectionTestTarget, ConnectionStatus, LevelKind, LevelRef, ITeamRef } from './api';
export { sdkAgentConnectionsApi } from './sdkApi';
export type { IAgentConnectionsClient } from './sdkApi';
export { createMemoryAgentConnectionsApi } from './memoryApi';
export type { MemoryAgentConnectionsApi, IMemoryAgentConnectionsOptions, IMemoryConnectionSeed } from './memoryApi';
export { withStandIn } from './fallbackApi';
export { createAgentConnectionsStore } from './store';
export type { AgentConnectionsStore, IStoreState, INavEntry, Pill } from './store';
