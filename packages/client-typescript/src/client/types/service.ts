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

import type { ScopeShortfall } from './credentials.js';

// ============================================================================
// SERVICE DEFINITION TYPES
// ============================================================================

/**
 * JSON Schema / UI schema pair for a single configuration section of a
 * service driver (e.g. "Pipe", "Source", "Global").
 */
export interface ServiceSection {
	/** JSON Schema describing the section's configurable properties. */
	schema: Record<string, unknown>;
	/** UI schema hints for rendering the section in the pipeline editor. */
	ui: Record<string, unknown>;
}

/**
 * Invoke slot descriptor for a service that supports control-plane invoke.
 * Each key in the invoke map names a slot (e.g. 'llm', 'tool', 'memory').
 */
export interface ServiceInvokeSlot {
	/** Human-readable description of what this slot expects. */
	description: string;
	/** Minimum number of connections required (0 = optional). */
	min: number;
	/** Maximum number of connections allowed (omitted = unlimited). */
	max?: number;
}

/**
 * Describes one input lane and its possible output lanes.
 */
export interface ServiceInputLane {
	/** The input lane name. */
	lane: string;
	/** Output lanes this input can produce. */
	output?: Array<{ lane: string }>;
}

/**
 * The credential a node runs on: its resolved `credentials` block. A node
 * with one takes its key from a connection of that credential type, never
 * from its own config. The node names the connection in its config
 * (`"connection": "<name>"`); a run finds that name as the caller's own, else
 * their home team's, else the organization's. A connection of that name that
 * is disabled, or does not allow what the node asks for, refuses the run.
 */
export interface ServiceCredentials {
	/** The credential type a connection must be of (e.g. "postgres"). */
	type: string;
	/** The type's display name. */
	label?: string;
	/**
	 * The node's settings a connection of the type narrows, one
	 * `{ field: '<setting>' }` each: the setting's value must be one the
	 * connection allows. `segment: true` says the value goes into a URL as one
	 * path segment, so it holds no `/` and a pattern's `*` never crosses one.
	 */
	scopes?: Array<{ field: string; segment?: boolean }>;
	/**
	 * When the block applies: each root setting named maps to the values that
	 * make it apply (`null` is the setting absent or empty), and every setting
	 * named must hold one; with no `when`, the node always takes a connection.
	 */
	when?: Record<string, Array<string | null>>;
	/**
	 * The credential modes of the type the node takes a connection in (the
	 * branches of the type's `credentialMode` selector, e.g. `["apiKey"]`); a
	 * connection in any other mode refuses the run. Absent: every mode.
	 */
	credentialModes?: string[];
}

/**
 * One setting of a node's own config that holds a secret (a property
 * flagged `"secret": true`), described by where it is written, never by a
 * value.
 */
export interface ServiceSecretField {
	/** Where the setting sits in the node's config (the property's resolved `path`). */
	path: string;
	/** The setting's title; its name when it has none. */
	title: string;
	/** Whether the node needs it. False for a setting inside each row of a list. */
	required: boolean;
}

/**
 * A service SUMMARY as returned per-entry by the list form of
 * `rrext_services` (`getServices()`): the display fields a client needs to
 * render the canvas / node palette. The node's icon is referenced by id
 * into the response's deduplicated {@link ServicesResponse.icons} table.
 * Configuration schema is NOT included — fetch the full
 * {@link ServiceDefinition} via `getService()` when the user opens the
 * configure panel. `credentials` and `secrets` say, for the whole catalog
 * from the list alone, which nodes need a credential and of which type.
 *
 * @example
 * ```typescript
 * const { services } = await client.getServices();
 * const ocr = services['rocketride.ocr'];
 * console.log(ocr.title, ocr.classType);
 * ```
 */
export interface ServiceSummary {
	/** Human-readable display name. */
	title: string;
	/** Protocol URI scheme (e.g. "rocketride.filesys://", "rocketride.agent_rocketride://"). */
	protocol: string;
	/** URL prefix used for default URL mapping. */
	prefix: string;
	/** Account plans this driver is available for (null = all plans). */
	plans: string[] | null;
	/** Bitmask of {@link PROTOCOL_CAPS} flags. */
	capabilities: number;
	/** Categorisation tags (e.g. ["source"], ["agent", "tool"]). */
	classType: string[];
	/** Bitmask of supported UI actions (deletion, export, download). */
	actions: number;
	/** Human-readable description of the driver. */
	description?: string;
	/** Lane mapping: input lane name -> array of output lane names. */
	lanes?: Record<string, string[]>;
	/** Structured input/output lane definitions. */
	input?: ServiceInputLane[];
	/** Control-plane invoke slot definitions. */
	invoke?: Record<string, ServiceInvokeSlot>;
	/**
	 * How work reaches a source: every unit of work arrives as a caller's
	 * request, it listens on an outside channel, or it reads a store on its
	 * own. Declared by sources only; a source that declares none is a scan.
	 */
	sourceKind?: 'request' | 'listener' | 'scan';
	/** The most the node can do with any settings; a node that declares none counts as `destructive`. */
	permission?: 'read' | 'write' | 'destructive';
	/** Tile/card rendering hint for the pipeline editor. */
	tile?: Record<string, unknown>;
	/**
	 * Opaque id into the response's deduplicated {@link ServicesResponse.icons}
	 * table. Absent when the node ships no icon (or the file is unreadable)
	 * — clients render their built-in unknown icon. Ids are stable only
	 * within one response; never persist them across reloads.
	 */
	icon?: string;
	/** External documentation URL. */
	documentation?: string;
	/** The credential the node runs on. Present only on a node with a `credentials` block. */
	credentials?: ServiceCredentials;
	/**
	 * The settings of the node's own config that hold a secret. Present only
	 * on a node with no `credentials` block that has such settings.
	 */
	secrets?: ServiceSecretField[];
	/**
	 * The digest of the node version the server serves this caller: for a
	 * node the rail serves, its publish row's digest; for a node the engine
	 * serves itself, a digest of its full definition, so an edited definition
	 * gives another digest. A client that keeps definitions (the workspace
	 * catalog sync) asks again only for a node whose digest changed. A server
	 * that predates it sends none.
	 */
	sha256?: string;
}

/**
 * One resolved configuration property of a service, as the engine emits
 * it in the full definition's `properties`. Besides the authored members
 * (`type`, `title`, `enum`, a group's `properties`, ...) every leaf
 * carries its `path`.
 *
 * A list `enum` entry is a bare value, a `[value, label]` pair, or a pair
 * with its flags as a third member (`["echo", "Echo", { "deprecated": true }]`).
 * A selector's `enum` maps each choice to its branch,
 * `{ title?, deprecated?, properties? }`. A deprecated choice is accepted
 * where it is stored and is never a default: a declared default that is one
 * gives way to the first choice that is not.
 */
export interface ServiceProperty {
	/** The property's (short) name. */
	name: string;
	/**
	 * The dotted key the leaf's value is stored under in a node's config
	 * (e.g. `access`, `service.customerId`). A property referenced by the
	 * identical specifier in every branch of a selector is hoisted to the
	 * parent path; otherwise a branch property is at `parent.branch.leaf`.
	 * Absent on a grouped subsection, whose children carry the dotted path.
	 */
	path?: string;
	/**
	 * Kept where it is in use and no longer offered: a form hides the
	 * property unless a value is stored for it, and validation warns of it.
	 * A deprecated property is never required.
	 */
	deprecated?: boolean;
	/** The remaining authored members, passed through by the engine. */
	[member: string]: unknown;
}

/**
 * The value space of a pipeline parameter. `param` is legal only on
 * plain-field and enum-selector scalars, so a parameter value is always
 * one of these.
 */
export type ServiceParamValue = string | number | boolean;

/**
 * The self-contained descriptor of one pipeline parameter: a property the
 * node flagged `"param": true`. Copied from the resolved leaf, so a value
 * is validated from the descriptor alone.
 */
export interface ServiceParamDescriptor {
	/** The target leaf's `path` (the `configKey` of a `parameters` map entry). */
	field: string;
	/** The leaf's type (`string`, `integer`, `number`, `boolean`, ...). */
	type: string | null;
	/** Display title. */
	title: string | null;
	/** Description. */
	description: string | null;
	/** The leaf's default; `null` when the node declares none. */
	default: ServiceParamValue | null;
	/** Allowed values, when the leaf is an enum. */
	enum?: ServiceParamValue[];
	/** Lower bound, when the leaf declares one. */
	minimum?: number;
	/** Upper bound, when the leaf declares one. */
	maximum?: number;
}

/**
 * A FULL service definition, returned by the single-service
 * `rrext_services` call (`getService()`). Extends the summary with the
 * resolved configuration schema: the `properties` tree and the `params`
 * descriptors.
 */
export interface ServiceDefinition extends ServiceSummary {
	/** The resolved configuration properties, every leaf with its `path`. */
	properties?: ServiceProperty[];
	/** Descriptors of the `param`-flagged properties, in schema order. */
	params?: ServiceParamDescriptor[];
	/**
	 * On `getService(name)`'s answer: the digest of the version this answer
	 * is, which can be newer than the list's when a node was published
	 * between the two requests. It describes the answer and is not part of
	 * the definition; the workspace catalog sync records it and writes the
	 * definition without it. A server that predates it sends none.
	 */
	sha256?: string;
	/** Dynamic configuration sections (e.g. "Pipe", "Source", "Global"). */
	[section: string]: unknown;
}

/**
 * Response from `getServices()`: a map of logical type names to their
 * service summaries, the deduplicated icon table, and a version field.
 */
export interface ServicesResponse {
	/** Map of full node name (e.g. "rocketride.ocr", "rocketride.filesys") to its summary. */
	services: Record<string, ServiceSummary>;
	/**
	 * Deduplicated icon table: icon id -> raw SVG text. Many nodes share
	 * byte-identical icons, so each distinct SVG appears once and services
	 * reference it via their `icon` id. Sanitize before injecting into the
	 * DOM.
	 */
	icons?: Record<string, string>;
	/** Engine services version. */
	version?: number;
}

// ============================================================================
// VALIDATION TYPES
// ============================================================================

/**
 * A single validation error or warning from pipeline validation.
 */
export interface ValidationError {
	/** Human-readable error/warning message. */
	message: string;
	/** Component ID that caused the issue (if applicable). */
	id?: string;
}

/**
 * Why a node cannot run on the connection it names: the reason a
 * `TASK_AUTH_REQUIRED` refusal's `missing` entry and a validation's
 * `credentials` entry carry.
 *
 * - `no_connection_name`: the node's config names no connection.
 * - `name_not_found`: no connection of the node's type has that name among
 *   the caller's own, their home team's and the organization's.
 * - `connection_disabled`: the connection the name found is disabled.
 * - `sign_in_needed`: the connection the name found needs signing in again.
 * - `not_allowed`: the connection the name found does not allow what the node asks for.
 * - `connection_mismatch`: the connection is for another account than the node's config names.
 * - `no_keyring`: the server keeps no connections.
 * - `unavailable`: the run is another person's.
 *
 * A connection that is disabled, needs signing in or does not allow what the
 * node asks for refuses the run: the next level's connection of that name is
 * never used in its place.
 */
export type CredentialBindingReason = 'no_connection_name' | 'name_not_found' | 'connection_disabled' | 'sign_in_needed' | 'not_allowed' | 'connection_mismatch' | 'no_keyring' | 'unavailable';

/**
 * Whether one node that needs a connection now (its `credentials` block
 * applies) can run on the one its config names, for the caller, as
 * `validate()` found it: the lookup a start makes, stopped before any secret
 * is opened. Validation writes nothing.
 */
export interface CredentialBinding {
	/** The node's id. */
	node: string;
	/** The node's title: the name the pipeline gives the component, else its service's title. */
	title?: string;
	/** The credential type it needs. */
	type: string;
	/** The type's display name. */
	label: string;
	/** The connection name its config gives, or null when it names none. */
	name: string | null;
	/**
	 * `bound`: the name finds an active connection that allows what the node asks for.
	 * `insufficient`: it finds one that does not (`not_allowed`, `connection_mismatch`).
	 * `unbound`: the node cannot run for another reason (`reason`).
	 * `unchecked`: the server keeps no connections (`no_keyring`).
	 */
	status: 'bound' | 'unbound' | 'insufficient' | 'unchecked';
	/** Why, when not bound. */
	reason?: CredentialBindingReason;
	/** The node's own sentence, naming its connection and never the node, as a refusal's entry says it: present with `reason`. */
	message?: string;
	/** Whose connection the name found: the caller's own, their home team's or the organization's; present when one was found. */
	level?: 'user' | 'team' | 'org';
	/** The connection the name found, when the caller may see it. */
	connection?: { id: string; name: string };
	/** Each setting the node asks for a value of that the connection does not allow, with that value: present for `not_allowed`. */
	missing?: ScopeShortfall[];
}

/**
 * Result of a pipeline validation via `validate()`.
 *
 * The engine checks required fields and component references, then the
 * pipeline against the services it names: providers, control entries and
 * lanes. The result contains any errors and warnings found.
 */
export interface ValidationResult {
	/** Validation errors — a run can start despite a wiring error. */
	errors: ValidationError[];
	/** Validation warnings — pipeline may still execute. */
	warnings: ValidationError[];
	/**
	 * Each node that needs a connection now, bound or not for the caller, in
	 * the pipeline's order: present when any node needs one.
	 */
	credentials?: CredentialBinding[];
	/** Additional fields from the engine response. */
	[key: string]: unknown;
}

// ============================================================================
// PROTOCOL CAPABILITY FLAGS
// ============================================================================

/**
 * Protocol capability flags for service drivers.
 *
 * Each flag is a single bit in a uint32 bitmask describing what a service
 * driver supports. Values are returned by the engine in the `capabilities`
 * field of a service definition and can be tested with bitwise AND.
 *
 * @example
 * ```typescript
 * const services = await client.getServices();
 * const svc = services.services['my_driver'];
 * if (svc.capabilities & PROTOCOL_CAPS.GPU) {
 *   console.log('Driver requires a GPU');
 * }
 * ```
 */
export enum PROTOCOL_CAPS {
	/** No capabilities */
	NONE = 0,

	/** Supports the file permissions interface */
	SECURITY = 1 << 0,

	/** Is a filesystem interface */
	FILESYSTEM = 1 << 1,

	/** Supports the substream interface */
	SUBSTREAM = 1 << 2,

	/** Uses a network interface */
	NETWORK = 1 << 3,

	/** Uses datanet or streamnet interfaces */
	DATANET = 1 << 4,

	/** Uses delta queries to track changes */
	SYNC = 1 << 5,

	/** Internal — will not be returned in services.json */
	INTERNAL = 1 << 6,

	/** Supports data catalog operations */
	CATALOG = 1 << 7,

	/** Do not monitor for excessive failures */
	NOMONITOR = 1 << 8,

	/** Source endpoint does not use include */
	NOINCLUDE = 1 << 9,

	/** Driver supports the invoke function */
	INVOKE = 1 << 10,

	/** Driver supports remoting execution */
	REMOTING = 1 << 11,

	/** Driver requires a GPU */
	GPU = 1 << 12,

	/** Driver is not SaaS compatible */
	NOSAAS = 1 << 13,

	/** Focus on this driver */
	FOCUS = 1 << 14,

	/** Driver is deprecated */
	DEPRECATED = 1 << 15,

	/** Driver is experimental */
	EXPERIMENTAL = 1 << 16,

	/** Retired: the server sets it on no node and reads it nowhere (engines share by shape) */
	MULTITENANT = 1 << 17,
}
