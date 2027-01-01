// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// shell/core - the DOM-free entry: types and pure helpers only
// =============================================================================
//
// The shell has two doors. `shell` (api.ts) is the app-facing barrel: React
// components, hooks, the client singleton - a browser realm's surface. This
// entry is the other one, and it carries only what needs no browser: the
// op-bus protocol, the workspace model, and the pure helpers over them.
//
// WHO NEEDS IT. The VS Code extension host runs in plain Node and cannot take
// the React barrel, so it used to reach past both doors into
// packages/shell/src/<leaf>, with the leaves it was allowed to reach listed by
// hand in eslint.config.mjs. This entry replaces that list: one door, and a
// rule a reader can check. apps/shared comes here for the same reason - the
// extension host imports apps/shared modules, so whatever those pull in
// reaches the host too.
//
// WHAT MAY BE ADDED. A member belongs here only when its module reaches no
// DOM, no React and no other browser-only API, transitively. A `document` or
// `window` touch, a component or a hook disqualifies it; `globalThis
// .localStorage` read through a guard does not (workspaceStore does exactly
// that). Appending is expected and cheap: export the name the next host-side
// need asks for. Curated by hand, like api.ts - an `export *` would let a
// browser-only import in by accident.
//
// NOT THE CONTRACT. `shell:freeze` bundles api.ts alone, so nothing here is
// frozen by this file. Most of these members are on the barrel as well and are
// frozen THERE; the few that are not (the client op constants, WorkspaceStore,
// Partition, encodeMessageData and the external-URL guard) are in-repo
// only. The packed shell.tgz does not carry this entry
// either: pack-shell.js crafts its own exports map and ships one .d.ts, the
// frozen barrel, so offering this door to standalone repos needs a types
// artifact for it first.
// =============================================================================

// The op bus - the protocol every realm speaks, and the registration helpers.
export { createOpBus, registerOpHandlers } from './ops/busOps';
export type { IOpBus, OpImplTable, ShellOpMap, ShellOpSpec } from './ops/busOps';

// Client ops - the host's view of the SDK singleton's bus surface.
export { CLIENT_EVENT_OP, CLIENT_LOGOUT_OP, registerClientOps } from './ops/clientOps';
export type { ClientOpMap } from './ops/clientOps';

// Retained snapshots, and the router that carries ops between realms.
export { createRetainedRegistry } from './ops/retained';
export type { IRetainedRegistry } from './ops/retained';
export { createBusRouter } from './ops/busBridge';
export type { IBusEndpoint, IBusRouter, SummonLookup } from './ops/busBridge';

// The external-URL guard: the generic half of every `host.openExternal`.
export { EXTERNAL_URL_SCHEMES, assertExternalUrl } from './ops/externalUrl';

// Whether a field's name says it holds a secret: the debug log's rule and the agent's tool results'.
export { secretKind } from './util/secretNames';
export type { SecretKind } from './util/secretNames';

// The workspace model - partitions, the store, the fs capability.
export { SHELL_PARTITION, WorkspaceStore, appPartition } from './workspace/workspaceStore';
export type { Partition } from './workspace/workspaceStore';
export type { ChangeKind, CommitResult, LayerMeta, PendingState, WorkspaceFs } from './workspace/workspaceFs';

// The sidebar's module list: its reader, its writer and the edits, pure
// string handling over a prefs bag.
export {
	BUILTIN_PIN_PREFIX,
	DEV_TOOL_PINS_KEY,
	addModule,
	readModuleList,
	removeModule,
	storeToolIds,
	writeModuleList,
} from './workspace/devToolPins';
export type { ModuleListStore } from './workspace/devToolPins';

// The app-configuration shapes a host reads and mirrors.
export type { AppConfiguration, AppManifestEntry, SettingSchema } from './components/workspace/types';

// The prefs topics a host mirrors onto its own storage.
export { prefsTopic, settingsTopic } from './components/workspace/prefsStore';

// The DAP wire codec, for a host that forwards messages itself.
export { encodeMessageData } from './connection/binaryWire';
