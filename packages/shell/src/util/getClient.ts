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

import { ConnectionManager } from '../connection/connection';

/**
 * Returns the shared RocketRideClient instance, or `null` if not yet initialised.
 *
 * Convenience wrapper for call sites that need the client outside of a
 * React component. Prefer `ConnectionManager.getInstance().getClient()` for
 * new code.
 *
 * This is the shared client itself, not an app's view of it: it sees no React
 * scope, so a `use()` or spec `submit()` made through it carries no `appId`.
 * An app running its own pipeline takes the client from `useShellConnection()`
 * or `useClient()`, which stamp the app's id, or passes `appId` itself.
 */
export function getClient() {
	return ConnectionManager.getInstance().getClient();
}
