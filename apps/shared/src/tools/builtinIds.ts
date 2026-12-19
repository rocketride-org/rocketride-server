// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// BUILTIN TOOL IDS — the resident tools' ids, as a PURE leaf
// =============================================================================
//
// builtins.tsx registers each builtin tool under its id here (the registry
// makes its module-list entry `builtin.<id>`). The ids live apart from the
// registry so a module can name a builtin without loading the asset-bearing
// registration. The same split as toolSettings.ts.
// =============================================================================

import { BUILTIN_PIN_PREFIX } from 'shell/core';

/** The builtin tools' ids, in registration order. */
export const BUILTIN_TOOL_IDS = {
	agent: 'agent',
	apps: 'apps',
	nodes: 'nodes',
	pipelines: 'pipelines',
} as const;

/** The Agent's module-list entry. */
export const AGENT_PIN_ID = `${BUILTIN_PIN_PREFIX}${BUILTIN_TOOL_IDS.agent}`;
