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

// =============================================================================
// APP CLIENT — an app's spec runs carry the app's id
// =============================================================================
//
// Every app on the page shares ONE client (useShellConnection() returns the
// ConnectionManager's), so a call cannot tell which app made it. A spec run
// without `appId` runs in the CALLER's developer namespace, and an
// organization that has claimed no developer id is refused: a store app
// worked for its author and failed for its first customer, and its usage was
// never attributed to it.
//
// The shell therefore scopes each app: ShellLayout puts <AppClientScope>
// around the mounted app, and AppLayout carries the same scope onto the
// sidebar and status-bar nodes it hands the shell chrome (they render
// outside the app's subtree). Inside a scope, useShellConnection().client is a
// VIEW of the shared client whose use() and submit() add the app's id to a
// spec call that sets none. Everything else is the shared client's own:
// there is no second socket, and monitors, events and identity are unchanged.
//
// Only a registry name stamps (`developerId.slug`, the form the server
// takes). First-party apps carry bare ids and a dev preview of an
// organization without a developer id runs as `local.<slug>`, which never
// goes on the rail; neither is stamped, so their runs stay the caller's.
// The shell's own screens (Home, Settings) sit outside every scope.
//
// getClient() and ConnectionManager.getInstance().getClient() cannot see a
// React scope and stay unstamped: a module-level "current app" would stamp a
// backgrounded app's late call with another app's id.
//
// An app runs its OWN pipe by reference with `app: { pipe }` on use(),
// submit() or validate(): the view fills `app.appId` and `app.version`
// (the registry version the shell loaded the app from), so the server loads
// the pipe from exactly the version whose UI is running. A call's own
// members win, as with `appId`.
//
// Every use(), submit() and restart() that sends a pipeline to run, as a
// body or by reference, also says which app sent it: `sentFrom` is always
// the scope's app, whatever the call passes. The server keeps it on the run,
// and consent asks about an app published outside the person's organization
// before its runs use their connections. `appId` labels whom a run is FOR;
// `sentFrom` says where it CAME FROM. A name call and a validation send no
// pipeline to run and carry no mark.
//
// This is a convention, not a boundary: app code runs in the shell's own
// realm and can reach the unmarked client (getClient()) or the session's
// token. It marks honest apps and accidents only.
// =============================================================================

import React, { createContext, useContext, useMemo } from 'react';
import type { ReactNode } from 'react';
import type { PIPELINE_RESULT, RocketRideClient, SUBMIT_RESULT, SubmitOptions } from 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/** The options a spec call takes: just the members the stamp reads or adds. */
interface ISpecOptions {
	appId?: string;
	pipeline?: unknown;
	filepath?: string;
	app?: { appId?: string; pipe: string; version?: number };
	sentFrom?: string;
}

/** Props for {@link AppClientScope}. */
export interface AppClientScopeProps {
	/** The id the shell loaded the app under (its manifest entry's id). */
	appId: string;
	/** The registry version the shell loaded the app from (none for a dev preview). */
	version?: number;
	/** The app's nodes. */
	children: ReactNode;
}

/** The app a scope stamps: its registry name and the registry version the shell loaded. */
export interface StampedApp {
	/** The stampable id (see {@link stampableAppId}). */
	appId: string;
	/** The registry version the shell loaded the app from, when there is one. */
	version?: number;
}

// =============================================================================
// THE STAMPABLE ID
// =============================================================================

/** The reserved namespace of a dev preview without a developer id. */
const LOCAL_NAMESPACE = 'local';

/**
 * The id an app's runs are stamped with, or null when they are not stamped.
 *
 * A registry name (`developerId.slug`, at least one dot) outside the reserved
 * `local` namespace. A bare id is a first-party app's and the server refuses
 * it; `local.*` is a dev preview's scratch name.
 *
 * @param appId - The id the shell loaded the app under.
 * @returns The id to stamp, or null.
 */
export function stampableAppId(appId: string): string | null {
	const dot = appId.indexOf('.');
	if (dot <= 0) return null;
	return appId.slice(0, dot) === LOCAL_NAMESPACE ? null : appId;
}

// =============================================================================
// THE STAMPED VIEW
// =============================================================================

/**
 * The options with the app added. A spec call that sets no `appId` gets the
 * app's id; a call naming the app's own pipe (`app`) gets the app's id and the
 * version the shell loaded in `app`, for the members it leaves out (the
 * version only when the call names this app, or none: another app's version
 * is never this scope's). A call's
 * own members win, and a name call (`submit({ name })`) is left alone: its
 * usage belongs to the named publication, and the server would list the id in
 * `ignored`.
 *
 * @param options - The call's options.
 * @param app - The app the scope stamps.
 * @returns The options to send.
 */
function stamped<T extends ISpecOptions>(options: T | undefined, app: StampedApp): T | undefined {
	if (!options) return options;
	if (options.app !== undefined) {
		// The scope's version is ITS app's: a call naming another app takes none from it
		const appId = options.app.appId ?? app.appId;
		const version = options.app.version ?? (appId === app.appId ? app.version : undefined);
		return { ...options, app: { ...options.app, appId, version } };
	}
	if (options.appId !== undefined) return options;
	if (options.pipeline === undefined && options.filepath === undefined) return options;
	return { ...options, appId: app.appId };
}

/**
 * The options with the app that sent them: a call that sends a pipeline to
 * run (a body or the app's pipe by reference) carries `sentFrom`, always the
 * scope's app; a call's own value is replaced, and an unset one filled. A
 * name call sends no pipeline and is left alone.
 *
 * @param options - The call's options.
 * @param app - The app the scope stamps.
 * @returns The options to send.
 */
function marked<T extends ISpecOptions>(options: T | undefined, app: StampedApp): T | undefined {
	if (!options) return options;
	if (options.pipeline === undefined && options.filepath === undefined && options.app === undefined) return options;
	return { ...options, sentFrom: app.appId };
}

/**
 * Why a call naming an app pipe cannot be sent: the call names no version, and
 * either it names another app (whose version this scope does not know) or the
 * scope has none. The scope has none when the app's running code came
 * from no registry version (a local or dev build), and a by-reference run
 * loads exactly one version's pipe, so the call is refused here, before any
 * request, and never sent with a guessed version nor as a pipeline body.
 *
 * @param options - The call's options.
 * @param app - The app the scope stamps.
 * @returns The refusal, or null when the call may go.
 */
function unversionedAppPipe(options: ISpecOptions | undefined, app: StampedApp): Error | null {
	if (options?.app === undefined || options.app.version !== undefined) return null;
	const named = options.app.appId ?? app.appId;
	// Another app's pipe: this scope's version is not its version
	if (named !== app.appId) {
		return new Error(`A by-reference call for ${named}'s pipe ${options.app.pipe} from ${app.appId} names no version: pass app.version for ${named}`);
	}
	if (app.version !== undefined) return null;
	return new Error(
		`${app.appId} is running code that came from no registry version (a local or dev build), so it cannot run its own pipe ` +
			`${options.app.pipe} by reference: deploy the app and open a deployed version, or pass app.version explicitly`,
	);
}

/** One view per (client, app id and version), so an app's client keeps its identity across renders. */
const views = new WeakMap<RocketRideClient, Map<string, RocketRideClient>>();

/**
 * A view of `client` that stamps the app on its spec runs.
 *
 * `use()`, `submit()` and `validate()` add the app (see {@link stamped});
 * `use()`, `submit()` and `restart()` say the app sent them (see
 * {@link marked}); every other member is the client's own, bound to it, so
 * state, monitors and events stay the shared client's.
 *
 * @param client - The shared client.
 * @param appId - A stampable app id (see {@link stampableAppId}).
 * @param version - The registry version the shell loaded the app from, when there is one.
 * @returns The view, the same one for the same client, id and version.
 */
export function appClientView(client: RocketRideClient, appId: string, version?: number): RocketRideClient {
	let byApp = views.get(client);
	if (!byApp) {
		byApp = new Map();
		views.set(client, byApp);
	}
	const key = version === undefined ? appId : `${appId}#v${version}`;
	let view = byApp.get(key);
	if (!view) {
		view = createView(client, { appId, version });
		byApp.set(key, view);
	}
	return view;
}

/**
 * Builds the view {@link appClientView} caches.
 *
 * @param client - The shared client.
 * @param app - The app the view stamps.
 * @returns The view.
 */
function createView(client: RocketRideClient, app: StampedApp): RocketRideClient {
	const use: RocketRideClient['use'] = (options) => {
		const refusal = unversionedAppPipe(options, app);
		return refusal ? Promise.reject(refusal) : client.use(marked(stamped(options, app), app));
	};
	// By token, submit() sends data to a run that already has its app: nothing is stamped
	function submit(options: SubmitOptions & { token: string }): Promise<PIPELINE_RESULT | undefined>;
	// Every other form starts a run, and is stamped as use() is
	function submit(options?: SubmitOptions & { token?: undefined }): Promise<SUBMIT_RESULT>;
	function submit(options: SubmitOptions = {}): Promise<SUBMIT_RESULT | PIPELINE_RESULT | undefined> {
		const { token, ...spec } = options;
		if (token !== undefined) return client.submit({ ...spec, token });
		const refusal = unversionedAppPipe(spec, app);
		return refusal ? Promise.reject(refusal) : client.submit(marked(stamped(spec, app), app));
	}
	// validate() takes no appId and runs nothing: only an app pipe it names is stamped
	const validate: RocketRideClient['validate'] = (options) => {
		const refusal = unversionedAppPipe(options, app);
		return refusal ? Promise.reject(refusal) : client.validate(options.app !== undefined ? stamped(options, app)! : options);
	};
	// restart() puts a new pipeline on a run: the app sent it
	const restart: RocketRideClient['restart'] = (options) => client.restart({ ...options, sentFrom: app.appId });

	// Each method bound once, so `view.on === view.on` holds as it does on the client
	const bound = new WeakMap<object, unknown>();

	return new Proxy(client, {
		get(target, prop) {
			if (prop === 'use') return use;
			if (prop === 'submit') return submit;
			if (prop === 'validate') return validate;
			if (prop === 'restart') return restart;
			const value: unknown = Reflect.get(target, prop, target);
			if (typeof value !== 'function') return value;
			let method = bound.get(value);
			if (!method) {
				method = value.bind(target);
				bound.set(value, method);
			}
			return method;
		},
	});
}

// =============================================================================
// THE SCOPE
// =============================================================================

/** The app whose subtree this is; null outside an app or for an unstamped one. */
const AppIdContext = createContext<StampedApp | null>(null);

/**
 * Scopes an app's nodes to the app: inside, the shell client stamps the app's
 * id on its spec runs, and the app and the version the shell loaded on a run
 * of its own pipe (when the id is stampable).
 *
 * @param props - See {@link AppClientScopeProps}.
 */
export const AppClientScope: React.FC<AppClientScopeProps> = ({ appId, version, children }) => {
	const stampable = stampableAppId(appId);
	const app = useMemo(() => (stampable === null ? null : { appId: stampable, version }), [stampable, version]);
	return <AppIdContext.Provider value={app}>{children}</AppIdContext.Provider>;
};

/**
 * The app this component belongs to, or null.
 *
 * @returns Its stampable id and the version the shell loaded, or null outside an app or for an app that is not stamped.
 */
export function useStampedApp(): StampedApp | null {
	return useContext(AppIdContext);
}

/**
 * The stampable id of the app this component belongs to, or null.
 *
 * @returns The id, or null outside an app or for an app that is not stamped.
 */
export function useStampedAppId(): string | null {
	return useContext(AppIdContext)?.appId ?? null;
}

/**
 * `node` carrying the current app scope, for nodes the shell renders outside
 * the app's subtree (AppLayout's sidebar and status bar).
 *
 * @param node - The node to carry the scope.
 * @param app - The app from {@link useStampedApp}.
 * @returns The node, wrapped when there is a scope to carry.
 */
export function withAppScope(node: ReactNode, app: StampedApp | null): ReactNode {
	if (node == null || app === null) return node;
	return <AppIdContext.Provider value={app}>{node}</AppIdContext.Provider>;
}

/**
 * The client this component should use: the stamped view inside an app's
 * scope, the client itself elsewhere.
 *
 * @param client - The shared client, or null.
 * @returns The client to hand the caller.
 */
export function useAppClient(client: RocketRideClient | null): RocketRideClient | null {
	const app = useStampedApp();
	return client && app ? appClientView(client, app.appId, app.version) : client;
}
