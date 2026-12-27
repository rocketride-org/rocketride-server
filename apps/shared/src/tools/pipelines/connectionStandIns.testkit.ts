// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Stand-ins for the shell's connection exports, for the pipelines tool's
 * node:test suites (imported by tests only).
 *
 * The test runner serves 'shell' from `scripts/stub-shell.cjs`, which names
 * every value it does not serve. These stand-ins behave as the shell's
 * contract describes `takesConnection`, `findConnection`,
 * `connectionProblem` (a stored value a list does not hold is not allowed),
 * `initialConnection`, `allowedValuesOf`, `withAllowedDefaults` and
 * `useConnections`, and draw
 * `ConnectionField`, `ConnectionPane` and `SelectMenu` as plain markup that records the
 * props they were given, so a suite proves this tool's rules around them.
 */

import React from 'react';
import type { IConnection } from 'shell';

/** The runner's CommonJS loader (the suites run as CommonJS under tsx). */
declare const require: (id: string) => Record<string, unknown>;

/** The credential type the suites use most. */
export const ANTHROPIC_TYPE = 'anthropic';

/** A type's display name, as the stand-ins word it. */
const LABELS: Record<string, string> = { anthropic: 'Anthropic', mysql: 'MySQL', postgres: 'PostgreSQL' };

/** The store a suite installs: what `useConnections` answers. */
export interface IStandInStore {
	status: 'loading' | 'ready' | 'error';
	connections: IConnection[];
	types: Array<{ type: string; label: string; standardName: string | null }>;
}

/** The props the last `ConnectionField`, `ConnectionPane` and `SelectMenu` drew with. */
export const drawn: { field: Record<string, unknown> | null; pane: Record<string, unknown> | null; menu: Record<string, unknown> | null } = { field: null, pane: null, menu: null };

/** The store `useConnections` answers; a suite replaces it. */
export const store: IStandInStore = { status: 'ready', connections: [], types: [] };

/**
 * A connection the person can see.
 *
 * @param fields - What differs from an active connection of the person's own of type anthropic.
 * @returns The connection.
 */
export function connectionOf(fields: Partial<IConnection> & { id: string; name: string }): IConnection {
	return { type: ANTHROPIC_TYPE, level: 'user', ownerName: 'Me', status: 'active', fields: {}, scopes: {}, canEdit: true, used: true, ...fields } as IConnection;
}

/** A service as the stand-ins read it: its block, the settings its connection narrows, and its properties. */
type StandInService = { credentials?: { type?: string; label?: string; scopes?: Array<{ field: string }> }; properties?: Array<{ name?: string; default?: unknown }> } | undefined;

/**
 * Whether a connection's entry allows a value: all, or a list holding it.
 *
 * @param entry - The connection's entry for the setting.
 * @param value - The value.
 * @returns True when allowed.
 */
function admits(entry: unknown, value: unknown): boolean {
	return entry === '*' || (Array.isArray(entry) && entry.includes(value));
}

/**
 * What a connection allows by setting, as the form takes it.
 *
 * @param service - The node's service.
 * @param connection - The connection its name finds.
 * @returns The allowed values, or undefined.
 */
function allowedValues(service: StandInService, connection: IConnection | undefined): Record<string, { entry: unknown; connection: string }> | undefined {
	const scopes = service?.credentials?.scopes ?? [];
	if (!connection || scopes.length === 0) return undefined;
	return Object.fromEntries(scopes.map(({ field }) => [field, { entry: (connection.scopes as Record<string, unknown>)[field], connection: connection.name }]));
}

/**
 * Whether a service declares a connection.
 *
 * @param service - The service.
 * @returns True when it has a credentials block.
 */
function takes(service: { credentials?: { type?: string } } | undefined): boolean {
	return Boolean(service?.credentials?.type);
}

/**
 * The connection a name finds: the used one of that type and name, ignoring case.
 *
 * @param connections - The connections.
 * @param type - The type.
 * @param name - The name.
 * @returns The connection, or undefined.
 */
function find(connections: IConnection[], type: string, name: string | undefined): IConnection | undefined {
	if (!name) return undefined;
	const named = connections.filter((connection) => connection.type === type && connection.name.toLowerCase() === name.toLowerCase());
	return named.find((connection) => connection.used) ?? named[0];
}

/** Installs the stand-ins on the runner's 'shell' module. */
export function installConnectionStandIns(): void {
	const shell = require('shell');
	shell.takesConnection = (service: { credentials?: { type?: string } } | undefined) => takes(service);
	shell.findConnection = find;
	shell.connectionProblem = (service: StandInService, config: Record<string, unknown>, connections: IConnection[]) => {
		if (!takes(service)) return null;
		const type = service!.credentials!.type!;
		const name = typeof config.connection === 'string' && config.connection.trim() ? config.connection : undefined;
		if (!name) return { reason: 'no_connection_name', text: 'has no connection yet: pick one in its settings, or add one' };
		const connection = find(connections, type, name);
		if (!connection) return { reason: 'name_not_found', text: `no ${LABELS[type] ?? type} connection called "${name}" is available to you` };
		if (connection.status === 'disabled') return { reason: 'connection_disabled', text: `${connection.name} (yours) is turned off`, connection };
		if (connection.status === 'auth_required') return { reason: 'sign_in_needed', text: `${connection.name} (yours) needs signing in again`, connection };
		// A stored value of a narrowed setting the connection does not allow
		for (const { field } of service?.credentials?.scopes ?? []) {
			const value = config[field];
			if (value !== undefined && !admits((connection.scopes as Record<string, unknown>)[field], value)) return { reason: 'not_allowed', text: `${connection.name} (yours) does not allow ${field} ${String(value)}`, connection };
		}
		return null;
	};
	shell.allowedValuesOf = allowedValues;
	shell.withAllowedDefaults = (properties: Array<{ name?: string; default?: unknown }> | undefined, config: Record<string, unknown>, allowed: Record<string, { entry: unknown }>) => {
		let next = config;
		for (const [field, { entry }] of Object.entries(allowed)) {
			const declared = properties?.find((property) => property.name === field)?.default;
			if (config[field] === undefined && Array.isArray(entry) && entry.length > 0 && !admits(entry, declared)) next = { ...next, [field]: entry[0] };
		}
		return next;
	};
	shell.initialConnection = (type: { type: string; standardName: string | null } | undefined, connections: IConnection[]) => {
		if (!type) return undefined;
		const ofType = connections.filter((connection) => connection.type === type.type);
		const standard = ofType.find((connection) => type.standardName && connection.name.toLowerCase() === type.standardName.toLowerCase());
		if (standard) return standard.name;
		return ofType.length === 1 ? ofType[0].name : undefined;
	};
	shell.useConnections = () => ({ ...store, context: null, refresh: async () => undefined });
	shell.ConnectionField = (props: Record<string, unknown>) => {
		drawn.field = props;
		return React.createElement('div', { 'data-connection-field': String(props.value ?? '') });
	};
	shell.ConnectionPane = (props: Record<string, unknown>) => {
		drawn.pane = props;
		return props.request ? React.createElement('div', { 'data-connection-pane': 'open' }) : null;
	};
	shell.SelectMenu = (props: { placeholder?: string; options?: Array<{ label: unknown }>; footer?: Array<{ label: string }> }) => {
		drawn.menu = props as Record<string, unknown>;
		const rows = [...(props.options ?? []).map((option) => String(option.label)), ...(props.footer ?? []).map((row) => row.label)];
		return React.createElement('div', { 'data-select-menu': props.placeholder ?? '' }, rows.join(' | '));
	};
}
