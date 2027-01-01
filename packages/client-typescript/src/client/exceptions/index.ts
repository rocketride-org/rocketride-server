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

import type { ConsentQuestion, ConsentReason, ConsentUse } from '../types/consent.js';
import type { CredentialScope, ScopeShortfall } from '../types/credentials.js';
import type { CredentialBindingReason } from '../types/service.js';

/**
 * One node a run cannot start for want of its connection: one entry of a
 * `TASK_AUTH_REQUIRED` refusal's `missing`.
 *
 * A node names its connection in its config (`"connection": "<name>"`). The
 * name is found as the caller's own, else their home team's, else the
 * organization's; a connection of that name that is disabled, needs signing
 * in again, or does not allow what the node asks for refuses the run. So does
 * one its owner has not allowed for the run (a {@link ConsentReason}), the
 * question then carried by `DAPException.consent`.
 */
export interface MissingCredential {
	/** The node's component id in the pipeline. */
	node: string;
	/** The node's title for people: the name the pipeline gives the component, else its service's title. */
	title?: string;
	/** The credential type the node declares (a provider, such as `qdrant`). */
	type: string;
	/** The type's display name (`Qdrant`). */
	label: string;
	/** The connection name the node's config gives; absent for `no_connection_name`. */
	name?: string;
	/** Why the node cannot run (see {@link CredentialBindingReason} and {@link ConsentReason}). */
	reason: CredentialBindingReason | ConsentReason;
	/** For an app's question: the pipeline file the node is in. */
	pipe?: string;
	/** Whose connection the name found: the caller's own, their home team's or the organization's; present when one was found. */
	level?: CredentialScope;
	/** The connection the name found, when the caller may see it. */
	credentialId?: string;
	/** For `not_allowed`: each setting the node asks for a value of that the connection does not allow, with that value. */
	scopes?: ScopeShortfall[];
	/** One sentence saying why, in the server's words, naming the node's connection (`Sales DB (yours) is disabled`). */
	text: string;
}

/** The levels a connection may belong to, as a refusal names them. */
const LEVELS: readonly string[] = ['user', 'team', 'org'];

/**
 * The scope shortfalls of one `missing` entry: each object with a string
 * `field`, its `value` as the server sent it.
 *
 * @param scopes - The entry's `scopes`, a list.
 * @returns The shortfalls, in the server's order.
 */
function shortfallsIn(scopes: unknown[]): ScopeShortfall[] {
	const shortfalls: ScopeShortfall[] = [];
	for (const raw of scopes) {
		if (typeof raw !== 'object' || raw === null) continue;
		const { field, value } = raw as Record<string, unknown>;
		if (typeof field === 'string') shortfalls.push({ field, value });
	}
	return shortfalls;
}

/**
 * The `missing` entries of a packet: each object with a string `node`,
 * `type`, `label`, `reason` and `text`, copied with only the fields the type
 * declares.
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
		const { node, title, type, label, name, reason, pipe, level, credentialId, scopes, text } = raw as Record<string, unknown>;
		if (typeof node !== 'string' || typeof type !== 'string' || typeof label !== 'string' || typeof reason !== 'string' || typeof text !== 'string') continue;
		const entry: MissingCredential = { node, type, label, reason: reason as MissingCredential['reason'], text };
		if (typeof title === 'string') entry.title = title;
		if (typeof name === 'string') entry.name = name;
		if (typeof pipe === 'string') entry.pipe = pipe;
		if (typeof level === 'string' && LEVELS.includes(level)) entry.level = level as CredentialScope;
		if (typeof credentialId === 'string') entry.credentialId = credentialId;
		if (Array.isArray(scopes)) entry.scopes = shortfallsIn(scopes);
		entries.push(entry);
	}
	return entries;
}

/** The code of a refusal of a call's `params`, whose `errors` say why per parameter. */
const PARAM_REJECTED = 'TASK_PARAM_REJECTED';

/**
 * One parameter a call passed that the server refused: one entry of a
 * `TASK_PARAM_REJECTED` refusal's `errors`.
 */
export interface ParamRejection {
	/** The parameter, by the public name the call gave it (`linkValidity`); empty when the call's `params` as a whole is refused (not a mapping). */
	name: string;
	/**
	 * Why, in the server's words: the choices, bounds or type the parameter
	 * allows, by its public name (`"linkValidity" must be one of [300, 900, 3600]`),
	 * or that the pipeline has no such parameter. Never the value sent.
	 */
	reason: string;
}

/**
 * The `errors` entries of a `TASK_PARAM_REJECTED` packet: each object with a
 * string `name` and a non-empty `reason`, copied with only those fields.
 *
 * @param value - The packet's `errors` (anything).
 * @returns The entries, in the server's order; none for anything that is not a list.
 */
function rejectionsIn(value: unknown): ParamRejection[] {
	// Step 1: only a list lists parameters
	if (!Array.isArray(value)) return [];

	// Step 2: each well-formed entry, copied with its two fields
	const entries: ParamRejection[] = [];
	for (const raw of value) {
		if (typeof raw !== 'object' || raw === null) continue;
		const { name, reason } = raw as Record<string, unknown>;
		if (typeof name === 'string' && typeof reason === 'string' && reason) entries.push({ name, reason });
	}
	return entries;
}

/**
 * The question of a packet: its subject and each well-formed use, kept as
 * the server sent them.
 *
 * @param value - The packet's `consent` (anything).
 * @returns The question; undefined for anything that is not one, or one with no well-formed use.
 */
function consentIn(value: unknown): ConsentQuestion | undefined {
	// Step 1: a subject with its publisher and name
	if (typeof value !== 'object' || value === null) return undefined;
	const { subject, uses } = value as Record<string, unknown>;
	if (typeof subject !== 'object' || subject === null || !Array.isArray(uses)) return undefined;
	const { kind, publisherOrgId, name } = subject as Record<string, unknown>;
	if ((kind !== 'pipeline' && kind !== 'app') || typeof publisherOrgId !== 'string' || typeof name !== 'string') return undefined;

	// Step 2: each use that names its node, its connection, whose it is and where its answer stands
	const kept = uses.filter((raw): raw is ConsentUse => {
		if (typeof raw !== 'object' || raw === null) return false;
		const use = raw as Record<string, unknown>;
		return ['node', 'type', 'name', 'connectionId'].every((key) => typeof use[key] === 'string') && typeof use.level === 'string' && LEVELS.includes(use.level) && typeof use.answerable === 'boolean' && typeof use.granted === 'boolean';
	});
	return kept.length ? { subject: subject as ConsentQuestion['subject'], uses: kept } : undefined;
}

/**
 * The Settings section of the Agent Connections page: where a
 * `TASK_AUTH_REQUIRED` refusal's `authUrl` sends a person. The server's
 * `CONNECTIONS_LANDING_SECTION`, the same value, so the section an `authUrl`
 * names is the one the Settings page lists.
 */
export const CONNECTIONS_LANDING_SECTION = 'agent-connections:agents';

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
	 * `TASK_COMPLETED`, `TASK_STOPPED`; `TASK_AUTH_REQUIRED` when nodes
	 * cannot run on the connection they name, listed in `missing`, with
	 * `authUrl`; `TASK_PARAM_REJECTED` when the call's `params` are refused,
	 * each parameter's reason in `errors`); classify on it rather than on the
	 * message text, which is written for people and may be reworded.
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
	 * The nodes a `TASK_AUTH_REQUIRED` refusal names: every node of the
	 * pipeline that cannot run on the connection it names, one entry each,
	 * so a caller fixes them all at once. Every exception this SDK constructs
	 * sets the field: an empty array for any other failure. It is declared
	 * optional only so that an exception type of an older contract, which
	 * predates the field, stays assignable to this one; read it as
	 * `err.missing ?? []`.
	 */
	public readonly missing?: readonly MissingCredential[];

	/**
	 * The parameters a `TASK_PARAM_REJECTED` refusal names, each with why, by
	 * the public name the call gave it, so a caller fixes them all at once.
	 * Every exception this SDK constructs sets the field: an empty array for
	 * any other failure (another packet's `errors`, a validation's, whose
	 * entries have another shape, is not read as one). Optional in the type
	 * for the same contract floors as `missing`; read it as `err.errors ?? []`.
	 */
	public readonly errors?: readonly ParamRejection[];

	/**
	 * Why a refusal was made when no node is to blame, so `missing` is
	 * empty: `publisher_left` on a `TASK_AUTH_REQUIRED` refusal of a personal
	 * publication's run with no person (a schedule, a webhook, a run-now)
	 * whose publisher is no longer a member of the organization. Absent when
	 * the packet carries none.
	 */
	public readonly reason?: string;

	/**
	 * Where a person manages the connections a `TASK_AUTH_REQUIRED` refusal
	 * names: the cloud's Settings, at the Agent Connections page.
	 * Absent on a server with no public web origin (OSS, desktop): open
	 * Settings › Agent Connections there instead.
	 */
	public readonly authUrl?: string;

	/**
	 * The question a `TASK_AUTH_REQUIRED` refusal carries when connections
	 * their owners have not allowed would be handed to an agent from another
	 * organization or to a node that is not a platform node: the subject and
	 * every use that needs consent, each with whether the person may answer
	 * for it (`answerable`) and whether it is allowed already (`granted`).
	 * Answer it with `client.consent.answer`, or `client.consent.request` for
	 * the uses an admin must allow. Absent on any other failure.
	 */
	public readonly consent?: ConsentQuestion;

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
	 * its `code`, `hint`, `missing`, `errors`, `reason`, `authUrl`, `consent`,
	 * `field`, `requires` and `fields` are read into typed fields.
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

		// Step 3: a credential refusal's nodes, always set (optional in the type
		// for the same floors); its reason and its page only when the packet has
		// them. Own fields all, so they cross a bus that copies own fields.
		this.missing = missingIn(this.dapResult.missing);
		const reason = this.dapResult.reason;
		if (typeof reason === 'string' && reason) this.reason = reason;
		const authUrl = this.dapResult.authUrl;
		if (typeof authUrl === 'string' && authUrl) this.authUrl = authUrl;
		const consent = consentIn(this.dapResult.consent);
		if (consent) this.consent = consent;

		// Step 4: a parameter refusal's reasons, always set (optional in the type for the same floors)
		this.errors = this.code === PARAM_REJECTED ? rejectionsIn(this.dapResult.errors) : [];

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
