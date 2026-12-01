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
// NODE-CONFIG CREDENTIALS — the host's keyring and pipeline, through context
// =============================================================================
//
// The node-config form stays context-free for everything but its host
// couplings, and this is the second one beside OAuthEnvContext: a host that
// can reach a keyring wraps the form in a CredentialsProvider naming the API
// and the pipeline the picks belong to. A host without one (sql-ui's
// connection editor, a server without keyring commands) provides nothing, and
// the node's credential line says choosing is not available there.
// =============================================================================

import { ReactElement, ReactNode, createContext, useContext, useMemo } from 'react';

import type { CredentialsApi } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** What the credential line needs from its host. */
export interface ICredentialsHost {
	/** The keyring seam. */
	api: CredentialsApi;
	/** The key the person's picks are stored under for the open pipeline. */
	pipelineKey: string;
}

/** Props for {@link CredentialsProvider}. */
export interface ICredentialsProviderProps {
	/** The keyring seam (the client-backed one, or the in-memory stand-in). */
	api: CredentialsApi;
	/** The open pipeline's key: a published pipe's registry address, such as `acme.docBrain`. */
	pipelineKey: string;
	/** The subtree that renders node-config forms. */
	children: ReactNode;
}

// =============================================================================
// CONTEXT
// =============================================================================

const CredentialsContext = createContext<ICredentialsHost | null>(null);

/**
 * Provides the keyring seam and the pipeline key to every credential line below.
 *
 * @param props - {@link ICredentialsProviderProps}.
 * @returns The provider element.
 */
export function CredentialsProvider({ api, pipelineKey, children }: ICredentialsProviderProps): ReactElement {
	// One value per (api, pipeline): a re-render of the host does not reload every line
	const value = useMemo(() => ({ api, pipelineKey }), [api, pipelineKey]);
	return <CredentialsContext.Provider value={value}>{children}</CredentialsContext.Provider>;
}

/**
 * The host's keyring and pipeline, or null where the host provides none.
 *
 * @returns The credentials host.
 */
export function useCredentialsHost(): ICredentialsHost | null {
	return useContext(CredentialsContext);
}
