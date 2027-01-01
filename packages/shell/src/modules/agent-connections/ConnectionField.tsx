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

/**
 * ConnectionField — the node screen's Connection field: the name a node gives
 * its connection, as a select-style trigger (the shell's SelectMenu) showing
 * `<name> · <whose>`. Its list has one row per name available to the person
 * for the type, each with View (someone else's) or Edit (one they may
 * change), then "Add connection…". View, Edit and Add ask the opener to open
 * the connection pane; choosing a row hands the name on.
 *
 * A node that names none takes, without asking, the name a dropped node
 * gets (`initialConnection`: the type's standard name when it finds one,
 * else the only connection of the type); with none of the type the field
 * says so with "Add connection…" beside it; with several it asks. The
 * trigger reads as wrong when the node names no connection ("No
 * connection"), or a name that finds none for the person ("<name> (not
 * available to you)"). A connection the name finds that is turned off or
 * signed out is said under the field in `statusProblem`'s words, which name
 * the admin who can put it right, with "Turn it on" or "Sign in again" when
 * it is the person's to fix. A node that takes only some credential modes
 * (`credentialModes`) lists only connections in them, adds only in them, and
 * a name that finds one in another mode is said under the field in the
 * server's words (`modeProblem`). A read-only canvas shows the name and nothing to
 * click. The field draws its own frame, titled Connection: a caller places
 * it as a whole, with its own description when it has one. The field reads
 * the realm's connections itself.
 */

import { CSSProperties, ReactElement, useEffect, useRef, useSyncExternalStore } from 'react';
import { Button } from '../../components/button/Button';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { SelectMenu } from '../../components/select-menu/SelectMenu';
import type { ISelectMenuOption } from '../../components/select-menu/SelectMenu';

import type { ConnectionPaneRequest } from './api';
import { credentialTypeLabel } from './connectionForm';
import { availableOfType, connectionLabel, findConnection, initialConnection, modeProblem, nameKey, statusProblem } from './connections';
import type { AgentConnectionsStore } from './store';
import { realmConnectionsStore } from './useConnections';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The field's element id. */
const FIELD_ID = 'rr-node-connection';

/** The trigger's words when the node names no connection. */
export const NO_CONNECTION = 'No connection';

/** The footer row that adds one. */
export const ADD_CONNECTION = 'Add connection…';

/** The verb that turns the person's own connection back on, from the field. */
const TURN_ON = 'Turn it on';

/** The verb that opens a signed-out connection's screen, where it is signed in again. */
const SIGN_IN_AGAIN = 'Sign in again';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The read-only name, as plain text.
	readOnly: {
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	// None of the type: the words and the verb on one line, wrapping in a narrow panel.
	none: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 8,
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The list with the line under it that says why its connection cannot serve.
	stack: {
		display: 'flex',
		flexDirection: 'column',
		gap: 6,
	} as CSSProperties,

	// Why the connection cannot serve, and the verb that fixes it when it is the person's to fix.
	problem: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 8,
		fontSize: 12,
		color: 'var(--rr-color-error)',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link ConnectionField}. */
export interface IConnectionFieldProps {
	/** The node's credential type. */
	type: string;
	/**
	 * The credential modes of the type the node takes (its credentials block's
	 * `credentialModes`): the list holds only connections in them, and "Add
	 * connection…" offers only them. Absent: every mode.
	 */
	credentialModes?: string[];
	/** The name the node gives its connection, or undefined. */
	value: string | undefined;
	/** The node names a connection: a row was picked. */
	onChange(name: string): void;
	/** View, Edit or Add was chosen: the opener opens the connection pane. */
	onOpenPane(request: ConnectionPaneRequest): void;
	/** Nothing opens. */
	disabled?: boolean;
	/** A read-only canvas: the name and nothing to click. */
	readOnly?: boolean;
	/** A line under the field, in the caller's words (the field draws its own frame and label). */
	description?: string;
}

/** Props for {@link ConnectionFieldOver}: the field over a given store. */
export interface IConnectionFieldOverProps extends IConnectionFieldProps {
	/** The store it reads. */
	store: AgentConnectionsStore;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The node screen's Connection field, over the realm's connections.
 *
 * @param props - {@link IConnectionFieldProps}.
 * @returns The field.
 */
export function ConnectionField(props: IConnectionFieldProps): ReactElement {
	return <ConnectionFieldOver {...props} store={realmConnectionsStore()} />;
}

/**
 * The Connection field over a given store.
 *
 * @param props - {@link IConnectionFieldOverProps}.
 * @returns The field.
 */
export function ConnectionFieldOver({ store, type, credentialModes, value, onChange, onOpenPane, disabled, readOnly, description }: IConnectionFieldOverProps): ReactElement {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
	const connections = state.data?.connections ?? [];
	const typeEntry = state.data?.types.find((candidate) => candidate.type === type);
	const label = typeEntry?.label ?? credentialTypeLabel(type);
	// The name finds its connection whatever its mode, as the server's lookup does; one in a mode the node does not
	// take is said under the field
	const found = findConnection(connections, type, value);
	// An add started here offers only the modes the node takes
	const addRequest: ConnectionPaneRequest = { mode: 'add', type, ...(credentialModes && credentialModes.length > 0 ? { credentialModes } : {}) };
	const named = value !== undefined && value.trim().length > 0;
	// Not yet read: the name as given, never "not available"
	const loaded = state.data !== null;
	const shown = found ? connectionLabel(found) : named ? (loaded ? `${value} (not available to you)` : value) : undefined;

	// A node that names none takes, without asking, the name a dropped node would get: the type's standard name
	// when it finds one, else the only connection of the type the person has; with several it is asked
	const offered = !named && loaded && !readOnly && !disabled ? initialConnection(typeEntry, connections, credentialModes) : undefined;
	const change = useRef(onChange);
	change.current = onChange;
	useEffect(() => {
		if (offered) change.current(offered);
	}, [offered]);

	// A connection the name finds that cannot serve this node: said under the field in the words every screen uses.
	// The mode comes first: turning on or signing in again a connection in a mode the node does not take cannot make
	// it serve. One in a mode the node takes that cannot serve any node (turned off, signed out) gets the one verb
	// that fixes it when it is the person's to fix
	const problem = found ? (modeProblem(found, credentialModes) ?? statusProblem(found)) : null;
	// A connection in a mode the node does not take has no verb here: another connection is picked from the list
	const fix =
		problem && found?.canEdit && !readOnly
			? problem.reason === 'connection_disabled'
				? { label: TURN_ON, onClick: () => store.actions.update(found.id, { status: 'active' }).then(() => undefined, (err: unknown) => console.log('[ConnectionField] turning the connection on was refused', err)) }
				: problem.reason === 'sign_in_needed'
					? { label: SIGN_IN_AGAIN, onClick: () => onOpenPane({ mode: 'edit', connectionId: found.id }) }
					: null
			: null;
	const problemLine = problem ? (
		<div style={styles.problem}>
			<span>{problem.text}</span>
			{fix && (
				<Button variant="secondary" small disabled={disabled} onClick={fix.onClick}>
					{fix.label}
				</Button>
			)}
		</div>
	) : null;

	// A read-only canvas: the name, nothing to click
	if (readOnly) {
		const name = (
			<span id={FIELD_ID} style={styles.readOnly}>
				{shown ?? NO_CONNECTION}
			</span>
		);
		return (
			<PropertyField id={FIELD_ID} title="Connection" description={description}>
				{problemLine ? (
					<div style={styles.stack}>
						{name}
						{problemLine}
					</div>
				) : (
					name
				)}
			</PropertyField>
		);
	}

	// One row per name available for the type, with View or Edit; a line saying none is when none is
	const available = availableOfType(connections, type, credentialModes);

	// None of the type and no name given: say so plainly, with the verb right there
	if (loaded && !named && available.length === 0) {
		return (
			<PropertyField id={FIELD_ID} title="Connection" required description={description}>
				<div id={FIELD_ID} style={styles.none}>
					<span>{`You have no ${label} connection yet.`}</span>
					<Button variant="secondary" small disabled={disabled} onClick={() => onOpenPane(addRequest)}>
						{ADD_CONNECTION}
					</Button>
				</div>
			</PropertyField>
		);
	}
	const options: ISelectMenuOption[] = available.length
		? available.map((connection) => ({
				id: connection.name,
				label: connectionLabel(connection),
				selected: named && nameKey(connection.name) === nameKey(value!),
				action: { label: connection.canEdit ? 'Edit' : 'View', onClick: () => onOpenPane({ mode: connection.canEdit ? 'edit' : 'view', connectionId: connection.id }) },
			}))
		: [{ id: '', label: `No ${label} connection is available to you`, disabled: true }];

	const menu = (
		<SelectMenu
			id={FIELD_ID}
			value={shown}
			placeholder={NO_CONNECTION}
			options={options}
			onSelect={(name) => {
				if (name) onChange(name);
			}}
			footer={[{ label: ADD_CONNECTION, onClick: () => onOpenPane(addRequest) }]}
			invalid={(loaded && !found) || problem !== null}
			disabled={disabled}
			aria-label="Connection"
		/>
	);

	return (
		<PropertyField id={FIELD_ID} title="Connection" required description={description}>
			{problemLine ? (
				<div style={styles.stack}>
					{menu}
					{problemLine}
				</div>
			) : (
				menu
			)}
		</PropertyField>
	);
}
