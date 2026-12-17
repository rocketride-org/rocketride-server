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
 * with one takes its key from a connection of that credential type, chosen
 * for the node per pipeline, never from its own config.
 */
export interface ServiceCredentials {
	/** The credential type a connection must be of (e.g. "postgres"). */
	type: string;
	/** The type's display name. */
	label?: string;
	/**
	 * What a connection of the type must allow for this node, as the node
	 * authored it: fixed scope names and `{ field: ... }` entries naming the
	 * config setting whose value is the target.
	 */
	scopes?: Array<string | Record<string, unknown>>;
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
 * Why a node's credential is not bound, or was not looked up.
 *
 * Not bound: `none_chosen` (a connection of the type is open to the caller,
 * none is chosen for the node), `no_connection_of_type` (none of the type is
 * open to them), `disabled` (the chosen connection is disabled or was
 * deleted), `chosen_unusable` (the chosen one moved level, changed type, or
 * names an address its type no longer takes), `no_keyring` (the server keeps
 * no connections), `connection_mismatch` (the chosen connection is for another
 * account than the node's config names: it comes with `level` and `connection`),
 * `lists_no_target` (a per-call node's chosen connection lists no target of
 * its own to choose from per call: it comes with `level` and `connection`).
 * Not looked up: `no_project_id`, `single_component`,
 * `signed_out`, `keyring_silent`, `session_changed`,
 * `pipeline_key_too_long`, `node_error` (the node's own credential settings
 * are refused in `errors`).
 */
export type CredentialBindingReason =
	| 'none_chosen'
	| 'no_connection_of_type'
	| 'disabled'
	| 'chosen_unusable'
	| 'no_keyring'
	| 'connection_mismatch'
	| 'lists_no_target'
	| 'no_project_id'
	| 'single_component'
	| 'signed_out'
	| 'keyring_silent'
	| 'session_changed'
	| 'pipeline_key_too_long'
	| 'node_error';

/**
 * Whether one node that needs a credential has one bound for the caller, as
 * `validate()` found it: the lookup a start makes, stopped before any secret
 * is opened.
 */
export interface CredentialBinding {
	/** The node's id. */
	id: string;
	/** The node's provider. */
	provider: string;
	/** The credential type it needs. */
	type: string;
	/**
	 * `bound`: a connection is chosen and allows what the node asks for.
	 * `insufficient`: one is chosen but does not allow all the node needs
	 * (`missing`); a connection the caller cannot view that lists no target
	 * for a per-call node is reported so too. `unbound`: none is usable
	 * (`reason`; `lists_no_target` only for a connection the caller can
	 * view). `unchecked`: not looked up (`reason`).
	 */
	status: 'bound' | 'unbound' | 'insufficient' | 'unchecked';
	/** Whose connection it is, the level that chose it: present when bound or insufficient (or unbound by `connection_mismatch` or `lists_no_target`). */
	level?: 'user' | 'team' | 'org';
	/** The connection: present when bound or insufficient (or unbound by `connection_mismatch` or `lists_no_target`), except at a team the caller's own `list` does not reach (a dev team read for a key with no home team): then `level` alone. */
	connection?: { id: string; name: string };
	/** What the node still needs: what its connection lacks when the connection is named (`connection` present), otherwise everything the node needs. Present when insufficient. */
	missing?: string[];
	/** Why: present when unbound or unchecked. */
	reason?: CredentialBindingReason;
	/** A sentence saying why: present with `reason`. */
	message?: string;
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
	 * Each node that needs a credential, bound or not for the caller, in the
	 * pipeline's order: present when any node needs one. The errors say the
	 * same of each unbound node, word for word.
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
