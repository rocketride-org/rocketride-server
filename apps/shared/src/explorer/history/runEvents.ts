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
// HISTORY — RUN EVENTS (the runner -> the history store)
// =============================================================================
//
// A one-way event bus, one per app. The runner knows when a run finished;
// the history store knows how to keep it. Neither needs to import the other,
// and the runner stays correct whether or not anything is listening — a run
// is never blocked by, or aware of, recording.
// =============================================================================

/** A run listener: called once per finished run. */
export type RunListener<E> = (endpointKey: string, entry: E) => void;

/** One app's run bus. */
export interface IRunEvents<E> {
	/**
	 * Announce that one run finished on one connection.
	 *
	 * Listener failures are swallowed: recording is a side channel and must
	 * never surface as a run failure.
	 *
	 * @param endpointKey - The connection's stable endpoint key.
	 * @param entry - The finished run's record.
	 */
	emitRun(endpointKey: string, entry: E): void;
	/**
	 * Subscribe to finished runs.
	 *
	 * @param callback - Called with the endpoint key and the entry.
	 * @returns The unsubscribe function.
	 */
	subscribeRuns(callback: RunListener<E>): () => void;
}

/**
 * Creates a run bus.
 *
 * @returns The bus, with no listeners.
 */
export function createRunEvents<E>(): IRunEvents<E> {
	const listeners = new Set<RunListener<E>>();
	return {
		emitRun(endpointKey, entry) {
			listeners.forEach((listener) => {
				try {
					listener(endpointKey, entry);
				} catch {
					// A broken listener must not break the run that just completed.
				}
			});
		},
		subscribeRuns(callback) {
			listeners.add(callback);
			return () => { listeners.delete(callback); };
		},
	};
}
