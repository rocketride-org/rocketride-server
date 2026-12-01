/**
 * MIT License
 * 
 * Copyright (c) 2026 Aparavi Software AG
 * 
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 * 
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 * 
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Base exception class for Debug Adapter Protocol (DAP) errors.
 * 
 * This exception wraps DAP error responses to provide structured access to
 * error information including file locations, line numbers, and other
 * contextual data returned by RocketRide servers.
 */
export class DAPException extends Error {
	public readonly dapResult: Record<string, unknown>;

	/**
	 * Machine-readable error code sent by the server, when the failure has one.
	 *
	 * Task failures carry one (`TASK_NOT_REGISTERED`, `TASK_AMBIGUOUS`,
	 * `TASK_COMPLETED`, `TASK_STOPPED`, and `TASK_ENV_CHANGED` when a `use()`
	 * of a pipeline already running with other `ROCKETRIDE_*` values is
	 * refused: restart the task to apply them, or pass `useExisting`; that
	 * refusal lists the variables in `names`); classify on it rather than on
	 * the message text, which is written for people and may be reworded.
	 */
	public readonly code?: string;

	/**
	 * Troubleshooting text the SDK attached for a developer, when there is any.
	 *
	 * Kept out of `message` so an application can show the message to an end
	 * user without the developer checklist.
	 */
	public readonly hint?: string;

	/**
	 * The names the server's error packet lists beside its code, as structured
	 * values to read instead of the message.
	 *
	 * A `TASK_ENV_CHANGED` refusal lists the `ROCKETRIDE_*` variables whose
	 * values differ from those the running pipeline uses (names only, never a
	 * value), so a caller can show them without parsing the message. Every
	 * exception this SDK constructs sets the field: an empty array when the
	 * packet lists none (any other failure, or a server that predates the
	 * field). It is declared optional only so that an exception type of an
	 * older contract, which predates the field, stays assignable to this one;
	 * under strict typing read it as `err.names ?? []`.
	 */
	public readonly names?: readonly string[];

	/**
	 * Wraps a DAP error packet: its `message` becomes the error message, and
	 * its `code`, `hint` and `names` are read into typed fields.
	 *
	 * @param dapResult - The server's error packet (or one the SDK built).
	 */
	constructor(dapResult: Record<string, unknown>) {
		// Step 1: the message people read, and the whole packet for anything else it carries
		const errorMessage = String(dapResult.message || 'Unknown DAP error');
		super(errorMessage);
		this.name = 'DAPException';
		this.dapResult = dapResult || {};

		// Step 2: the code and the hint, each only when the packet has one.
		// Optional so a frozen contract floor, whose ConnectionException predates
		// these fields, stays assignable where a callback takes one as a parameter.
		const code = this.dapResult.code;
		if (typeof code === 'string') this.code = code;
		const hint = this.dapResult.hint;
		if (typeof hint === 'string') this.hint = hint;

		// Step 3: the listed names, always set: the string entries of the
		// packet's list, or none. Optional in the type for the same floors.
		const names = this.dapResult.names;
		this.names = Array.isArray(names) ? names.filter((name): name is string => typeof name === 'string') : [];
	}
}

/**
 * Base exception for all RocketRide operations.
 * 
 * This is the root exception class for all RocketRide-specific errors.
 * Catch this exception type to handle any error that originates from
 * RocketRide operations while still having access to detailed error context.
 */
export class RocketRideException extends DAPException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'RocketRideException';
	}
}

/**
 * Exception raised for connection-related issues.
 * 
 * Raised when there are problems connecting to RocketRide servers,
 * maintaining connections, or when connections are lost unexpectedly.
 */
export class ConnectionException extends RocketRideException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'ConnectionException';
	}
}

/**
 * Exception raised when authentication fails (bad API key or credentials).
 */
export class AuthenticationException extends ConnectionException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'AuthenticationException';
	}
}

/**
 * Terminal reason for a public login or connect attempt cancelled by later
 * user intent: replacement credentials (`superseded`), `logout`, or `detach`
 * (`detached`).
 */
export type LoginAttemptCancellationReason = 'superseded' | 'logout' | 'detached';

/**
 * Raised when a public `login()` or `connect()` attempt is cancelled by newer
 * user intent. Callers may inspect `reason` to distinguish replacement,
 * logout, and detachment from transport or server failures.
 *
 * This deliberately extends Error directly: cancellation is control flow, not a
 * RocketRide server or protocol failure.
 */
export class LoginAttemptCancelledError extends Error {
	public readonly reason: LoginAttemptCancellationReason;

	constructor(reason: LoginAttemptCancellationReason) {
		super(reason);
		this.name = 'LoginAttemptCancelledError';
		this.reason = reason;
	}
}

/**
 * A command the server refused, such as starting or validating a pipeline.
 *
 * `code` says why, e.g. `NODE_NOT_ENTITLED`.
 */
export class CommandException extends RocketRideException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'CommandException';
	}
}

/**
 * Exception raised for data pipe operations.
 * 
 * Raised when there are problems with data pipes used for sending
 * data to pipelines, uploading files, or streaming operations.
 */
export class PipeException extends RocketRideException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'PipeException';
	}
}

/**
 * Exception raised for pipeline execution issues.
 * 
 * Raised when there are problems starting, running, or managing
 * RocketRide pipelines and processing tasks.
 */
export class ExecutionException extends RocketRideException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'ExecutionException';
	}
}

/**
 * Exception raised for input validation failures.
 * 
 * Raised when input data, configurations, or parameters don't meet
 * the requirements for RocketRide operations.
 */
export class ValidationException extends RocketRideException {
	constructor(dapResult: Record<string, unknown>) {
		super(dapResult);
		this.name = 'ValidationException';
	}
}
