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
// NODE-CONFIG — OAuth environment context (the sign-in's host coupling)
// =============================================================================
//
// A sign-in connection's "Sign in with Google" or "Sign in with Microsoft"
// (SignInControl) needs the broker's root, the return URL and, in a host
// that cannot open a window itself, a way to open the system browser. The
// host that draws the connection screen provides them through this context;
// with no provider the sign-in renders disabled.
// =============================================================================

import { createContext, useContext } from 'react';

/** What a sign-in needs from its host. */
export interface IOAuthEnv {
	/** The engine's OAuth2 root URL ('' = OAuth unavailable here). */
	oauth2RootUrl: string;
	/** The return URL the provider redirects back to. */
	oauthReturnUrl: string;
	/** Opens an external browser/window for the consent flow. */
	onOpenExternal?: (url: string) => void;
}

const OAuthEnvContext = createContext<IOAuthEnv>({ oauth2RootUrl: '', oauthReturnUrl: '' });

/** The provider a host wraps around the connection screen when it supports a sign-in. */
export const OAuthEnvProvider = OAuthEnvContext.Provider;

/**
 * The OAuth environment (safe defaults when no provider is present).
 *
 * @returns The current environment facts.
 */
export function useOAuthEnv(): IOAuthEnv {
	return useContext(OAuthEnvContext);
}
