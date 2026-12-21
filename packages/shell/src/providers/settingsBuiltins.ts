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
// SETTINGS BUILT-INS — the section sources the shell itself registers
// =============================================================================
//
// Workspace (order 15: Workspaces, Teams and People, then Requests) and
// Agent Connections (order 25, between Account and Integrations): the
// connection each agent node uses, per person, team and workspace, over the
// realm's connected client. A global group, not any one app's, so the shell
// registers its source
// once per realm, through the same registry an app's source would use
// (registerSettingsSections). SettingsProvider, which every SettingsPage
// comes from, imports this module, so the cloud's Settings overlay and VS
// Code's Settings tab list the group with no app having loaded first.
//
// The source is quiet until a settings page listens: its store loads on the
// first listener and stops listening on the last.
//
// Its own module, apart from SettingsProvider, so a test loads exactly what
// the shell registers without the page's whole import graph.
// =============================================================================

import { registerAgentConnectionsSettings } from '../modules/agent-connections/AgentConnectionsSettings';
import { registerRequestsSettings } from '../modules/requests/RequestsSettings';
import { registerWorkspaceSettings } from '../modules/account/WorkspaceSettings';

// =============================================================================
// REGISTRATION
// =============================================================================

registerAgentConnectionsSettings();
registerWorkspaceSettings();
registerRequestsSettings();
