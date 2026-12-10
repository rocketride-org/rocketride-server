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
 * One node a run cannot start for want of a connection: one entry of a
 * `TASK_AUTH_REQUIRED` refusal's `missing`.
 */
export interface MissingCredential {
	/** The node's component id in the pipeline. */
	node: string;
	/** The credential type the node declares (a provider, such as `qdrant`). */
	type: string;
	/** Why it cannot run, in words a person reads (no connection chosen, needs additional access, ...). */
	reason: string;
	/**
	 * The scope names and targets the node needs. Beside `credentialId`: what
	 * that connection is missing. Without it: everything the node needs, read
	 * from the pipeline, never anything of a connection. A per-call node's can
	 * hold `/per-call`: a marker for any target its connection lists, never a
	 * name to allow (`allow` refuses it); for a connection the person can view
	 * that lists no target it is the whole list, and the connection must list
	 * a target, or another be chosen.
	 */
	scopes?: string[];
	/**
	 * For a connection that does not allow enough: that connection's id.
	 * Absent when the connection chosen for the node is not one the person
	 * can view (their credentials `list` does not show it, or the run is
	 * another person's), and on every other reason.
	 */
	credentialId?: string;
	/**
	 * The node's sentence, as the refusal's message words it (the node id, its
	 * type and what it lacks, such as `"db_1" (postgres: ...)`). Absent from an
	 * older server.
	 */
	text?: string;
}

/**
 * The `missing` entries of a packet: each object with a string `node`,
 * `type` and `reason`, copied with only the fields the type declares.
 *
 * @param value - The packet's `missing` (anything).
 * @returns The entries, in the server's order; none for anything that is not a list.
 */
function missingIn(value: unknown): MissingCredential[] {
	// Step 1: only a list lists nodes
	if (!Array.isArray(value)) return [];

	// Step 2: each well-formed entry, its optional fields kept only when they have their type
	const entries: MissingCredential[] = [];
	for (const raw of value) {
		if (typeof raw !== 'object' || raw === null) continue;
		const { node, type, reason, scopes, credentialId, text } = raw as Record<string, unknown>;
		if (typeof node !== 'string' || typeof type !== 'string' || typeof reason !== 'string') continue;
		const entry: MissingCredential = { node, type, reason };
		if (Array.isArray(scopes)) entry.scopes = scopes.filter((scope): scope is string => typeof scope === 'string');
		if (typeof credentialId === 'string') entry.credentialId = credentialId;
		if (typeof text === 'string') entry.text = text;
		entries.push(entry);
	}
	return entries;
}

/**
 * The Settings section of the Agent Connections group's landing: where a
 * `TASK_AUTH_REQUIRED` refusal sends a person when it names no agent. The
 * server's `CONNECTIONS_LANDING_SECTION`, the same value, so the section an
 * `authUrl` names is the one the Settings page lists.
 */
export const CONNECTIONS_LANDING_SECTION = 'agent-connections:agents';

/** An agent's section is this prefix and its key (the server's `CONNECTIONS_AGENT_SECTION`). */
const CONNECTIONS_AGENT_SECTION = 'agent-connections:agent:';

/**
 * The Settings section of an agent's Agent Connections page: where a
 * `TASK_AUTH_REQUIRED` refusal sends a person for its `pipelineKey`. The key
 * is escaped as `encodeURIComponent` escapes it, as the server writes it into
 * `authUrl`.
 *
 * @param pipelineKey - The agent's key (a refusal's `pipelineKey`).
 * @returns The section id, such as `agent-connections:agent:dev%3AdocBrain`.
 */
export function agentConnectionsSection(pipelineKey: string): string {
	return `${CONNECTIONS_AGENT_SECTION}${encodeURIComponent(pipelineKey)}`;
}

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
	 * `TASK_COMPLETED`, `TASK_STOPPED` (also a data request to a task that is
	 * stopping), and `TASK_ENV_CHANGED` when a `use()`
	 * of a pipeline already running with other `ROCKETRIDE_*` values is
	 * refused: restart the task to apply them, or pass `useExisting`; that
	 * refusal lists the variables in `names`; `TASK_AUTH_REQUIRED` when nodes
	 * have no connection to use, listed in `missing`, with `authUrl` and
	 * `pipelineKey`); classify on it rather than on the message text, which
	 * is written for people and may be reworded.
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
	 * The nodes a `TASK_AUTH_REQUIRED` refusal names: every node of the
	 * pipeline that has no connection it may use, one entry each, so a caller
	 * asks for them all at once. Every exception this SDK constructs sets the
	 * field: an empty array for any other failure. Optional in the type for
	 * the same older contracts as `names`; read it as `err.missing ?? []`.
	 */
	public readonly missing?: readonly MissingCredential[];

	/**
	 * Where a person chooses the connections a `TASK_AUTH_REQUIRED` refusal
	 * names: the cloud's Settings, at the agent's Agent Connections page.
	 * Absent on a server with no public web origin (OSS, desktop): open
	 * Settings › Agent Connections there instead.
	 */
	public readonly authUrl?: string;

	/**
	 * The agent (pipeline) a `TASK_AUTH_REQUIRED` refusal is about, as its
	 * connections are kept: the `key` of its `AgentConnections` entry.
	 */
	public readonly pipelineKey?: string;

	/**
	 * The argument a `TASK_INVALID_ARGUMENT` refusal names, by its name
	 * (`name`, `scopes`, a node's id), never its value: the input a form
	 * shows the refusal at, as for a connection name another connection of
	 * the type already has.
	 */
	public readonly field?: string;

	/**
	 * The argument that answers a `TASK_INVALID_ARGUMENT` refusal, when one
	 * does: `secretFields` when a connection update changes where its key
	 * goes, or how safely, without the key. A form keys on this, never on the
	 * message text.
	 */
	public readonly requires?: string;

	/**
	 * Every argument a `TASK_INVALID_ARGUMENT` refusal names, when it names
	 * several (each field a connection update moved without the key), `field`
	 * being the first: a form marks them all at once.
	 */
	public readonly fields?: string[];

	/**
	 * Wraps a DAP error packet: its `message` becomes the error message, and
	 * its `code`, `hint`, `names`, `missing`, `authUrl`, `pipelineKey`,
	 * `field` and `requires` are read into typed fields.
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

		// Step 4: a credential refusal's nodes, always set like the names; its
		// page and agent only when the packet has them. Own fields all, so they
		// cross a bus that copies own fields.
		this.missing = missingIn(this.dapResult.missing);
		const authUrl = this.dapResult.authUrl;
		if (typeof authUrl === 'string' && authUrl) this.authUrl = authUrl;
		const pipelineKey = this.dapResult.pipelineKey;
		if (typeof pipelineKey === 'string' && pipelineKey) this.pipelineKey = pipelineKey;

		// Step 5: the argument an invalid-argument refusal names (R307), only when the packet has one
		const field = this.dapResult.field;
		if (typeof field === 'string' && field) this.field = field;
		const requires = this.dapResult.requires;
		if (typeof requires === 'string' && requires) this.requires = requires;
		const fields = this.dapResult.fields;
		if (Array.isArray(fields)) {
			const named = fields.filter((name): name is string => typeof name === 'string' && name !== '');
			if (named.length) this.fields = named;
		}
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
