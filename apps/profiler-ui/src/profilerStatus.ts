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

/** Status response from rrext_cprofile_status. */
export interface CProfileStatus {
	active: boolean;
	owner: string | null;
	session: string | null;
	runtime: number | null;
	has_report?: boolean;
	/** Whether the active session is owned by this connection (absent on older servers). */
	owned?: boolean;
}

/**
 * Extract a human-readable refusal or error sentence from a failed engine call.
 *
 * @param err - Caught rejection value.
 * @param fallback - Message used when the rejection carries no text.
 */
export function extractProfilerError(err: unknown, fallback: string): string {
	if (err instanceof Error && err.message.trim()) return err.message;
	if (typeof err === 'string' && err.trim()) return err;
	if (err && typeof err === 'object' && 'message' in err) {
		const msg = (err as { message?: unknown }).message;
		if (typeof msg === 'string' && msg.trim()) return msg;
	}
	return fallback;
}

/**
 * Format the sidebar's status line from the latest status snapshot.
 *
 * Returns `''` when no status is available (e.g. initial load or refused target).
 */
export function formatStatusLine(status: CProfileStatus | null): string {
	if (!status) return '';
	if (status.active) {
		return `Profiling "${status.session}" (owned by ${status.owner}, ${status.runtime?.toFixed(1)}s)`;
	}
	return `Idle${status.has_report ? ' (report available)' : ''}`;
}
