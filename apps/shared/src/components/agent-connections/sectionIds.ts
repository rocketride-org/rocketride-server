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
// AGENT CONNECTIONS — the settings group's section ids (pure, no imports)
// =============================================================================
//
// The ids the group's nav entries carry, apart from the store: a module that
// only links to a section (the auth-refusal offer, which the VS Code
// extension host loads too) takes the ids without the store, its model and,
// through them, the shell barrel the node-config model is served from.
// =============================================================================

// =============================================================================
// CONSTANTS
// =============================================================================

/** Every section id of the group starts with this. */
export const SECTION_PREFIX = 'agent-connections:';

// =============================================================================
// IDS
// =============================================================================

/**
 * The Connections landing's section id: the group's first entry, always
 * there. It keeps the id the group's landing always had, `…:agents`, since
 * the server's links name it (`types.CONNECTIONS_LANDING_SECTION`: an auth
 * refusal's Settings link when it names no agent).
 */
export const LANDING_ID = `${SECTION_PREFIX}agents`;

/**
 * An agent's section id.
 *
 * @param key - The agent's key.
 * @returns The id.
 */
export function agentSectionId(key: string): string {
	return `${SECTION_PREFIX}agent:${encodeURIComponent(key)}`;
}
