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
// makes its pin id `builtin.<id>`). The ids live apart from the registry
// because a process that cannot load it (the VS Code extension host: no
// React, no DOM) still has to name the builtins when it writes the toolbar
// list: a list that exists is the builtins' allowlist (workspace/devToolPins),
// so a first install that left them out would hide them in every host. The
// same split as toolSettings.ts.
// =============================================================================

import { BUILTIN_PIN_PREFIX } from 'shell/src/workspace/devToolPins';

/** The builtin tools' ids, in registration order (the strip's default order). */
export const BUILTIN_TOOL_IDS = {
	agent: 'agent',
	apps: 'apps',
	nodes: 'nodes',
	pipelines: 'pipelines',
} as const;

/**
 * Every builtin's pin id, in registration order, whichever host serves it.
 * The toolbar list is shared by the hosts that read one workspace, and an id
 * a host does not draw is kept there, not shown, so a write that materialises
 * the list names them all.
 */
export const ALL_BUILTIN_PIN_IDS: readonly string[] = Object.values(BUILTIN_TOOL_IDS).map((id) => `${BUILTIN_PIN_PREFIX}${id}`);

/** The Agent's pin id. */
export const AGENT_PIN_ID = `${BUILTIN_PIN_PREFIX}${BUILTIN_TOOL_IDS.agent}`;
