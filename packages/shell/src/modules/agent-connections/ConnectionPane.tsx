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
 * ConnectionPane — the one connection screen: a contained side panel (the
 * shell's DetailPanel with `contained`) that stacks over whatever panel is
 * open in its scope, with the back arrow to it. The node screen's Connection
 * field, the Play refusal, the assistant, the SQL app and Settings › Agent
 * Connections all open it with a {@link ConnectionPaneRequest}; it reads the
 * realm's connections itself ({@link realmConnectionsStore}).
 *
 * Where it draws: a contained panel covers the nearest ancestor that declares
 * itself an owning surface (`data-rr-overlay-root`), else the nearest
 * positioned ancestor, in place. A host that mounts it in a narrow column (a
 * VS Code sidebar) marks that column `data-rr-overlay-root` with
 * `position: relative; overflow: hidden`. Its body is one column: every field
 * stacks its label over its control, and the verbs wrap.
 *
 * Its modes:
 *   - Add: a new connection of a type. The name offered is the request's, or
 *     the type's standard name; when a connection of that name is already
 *     available to the person, the name starts empty and a line says that
 *     the same name would be used in its place. "Provided for" offers the
 *     levels the person may create at, and starts on the request's level
 *     when they may create there; an admin providing one for a team or the
 *     workspace is told that everyone there can use it. A person who may
 *     provide one only for themselves is not asked: one line says only they
 *     can use it. The open-source server (one person) says nothing of whom
 *     a connection is for.
 *
 * An add or override opened from a need (any request but Settings', whose
 * `full` draws every part at once) shows what the person must give: the
 * type's required fields with no default and its first secret field (the
 * key). The name (unless the person must choose one), "Provided for", the
 * other fields and what it allows wait under one closed "More options"
 * (the shell's Disclosure); a refused Add whose problem is in there opens
 * it. Test is not offered there.
 *   - View: someone else's connection, read only, with "Override with my
 *     own…" (for a team's or the workspace's).
 *   - Override: a new one of the person's own, same type, the name fixed,
 *     the plain fields copied and the secrets empty.
 *   - Edit: Save, Delete with confirmation, Test, and Disable (asked once,
 *     in the footer, saying what it does) or Enable. A rename warns that
 *     pipelines naming the old name will no longer find it.
 *
 * A connection that is not active says so above its fields, in View and in
 * Edit: "Disabled" (with who can enable it, for a viewer) or "Signed out:
 * sign in again".
 *
 * The fields are generated from the type's property definitions by the
 * node-config form itself (secrets masked with Replace and Remove, branches,
 * uploads). What a connection allows is kept beside its fields and drawn
 * under them from the settings its type narrows (AllowedEditor), read only
 * when viewing; the request's `service` (where the person came from) orders
 * and opens a choice's groups there: an override starts from the source's, a new one from what the
 * type starts one with; an add sends it, and a save sends the whole map when
 * it changed, which also makes the pane dirty. An edit that changes where a
 * connection's key goes needs the key entered again; a key's stated
 * destination refused by the server
 * reloads the connection and says where it points.
 *
 * A type that signs in more than one way holds one selector, `credentialMode`,
 * whose branches are its modes: the pane draws it and the chosen mode's
 * fields; opened from a need, the selector and the chosen mode's key on top.
 * An add started from a node that takes only some modes (the request's
 * `credentialModes`) offers those alone, and starts on the one when there is one.
 * An edit that moves a connection to another mode removes the held secrets the
 * new mode does not reach (`clearSecretFields`), named in "Removed when you
 * save" with their mode's title. A connection of such a type that states no
 * mode (saved before its type had modes) says so above its fields and offers
 * Save at once, which saves it with the mode shown.
 *
 * A sign-in connection (`google`, `microsoft`: a field of type `oauth2`, at the
 * top level or, for a type with modes, in the mode chosen, `user.grant`) draws no
 * input for its grant: under what it allows, the shell's
 * SignInControl asks the provider for exactly that, and hands back the grant
 * and what it really covers. What the connection allows is narrowed to that
 * only where the grant covers less than was asked ({@link allowedAfterSignIn}):
 * an access allowed "All" stays all, and every setting the sign-in does not
 * ask for stays as it was. A mode that holds no sign-in field (a service
 * account's key) draws no sign-in. An add needs the sign-in, and so does an
 * edit moved to a sign-in mode it holds no grant in; it sends the grant under
 * that field's path and what the connection then allows as `scopes`. Signing in
 * again on an edit sends the same; the server makes a signed-out connection
 * active when it stores the new grant. The control reads the host's OAuth environment
 * (OAuthEnvProvider around the pane); without one it renders disabled.
 *
 * The footer: [Delete] and [Disable] or [Enable] left (edit), [Override with my own…] left (view);
 * the primary verb ([Add connection] always when adding, [Save] once an edit
 * changes something) left of a stationary [Cancel] ([Close] when viewing).
 * Add or Save while a setting allows nothing asks once, in the footer,
 * "Save without allowing any <values>?" with [Go back] and [Save anyway].
 * Ticking "All" again over a text setting's listed values asks there too,
 * "Allow any <values>? The <n> listed are removed." with [Go back] and
 * [Allow all]; the editor is locked while it asks. A
 * dirty Cancel, X or Escape asks "Discard changes?". After an add the pane
 * hands the connection to `onSaved` and closes; after a save it hands it to
 * `onSaved` and stays open; after a delete it hands it to `onDeleted` and
 * closes.
 */

import { CSSProperties, ReactElement, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { Disclosure } from '../../components/disclosure/Disclosure';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { MORE_OPTIONS, flattenLeaves } from '../../components/node-config/model';
import type { IConfigProblem } from '../../components/node-config/validate';
import type { IConfigTree, INodeSchema } from '../../components/node-config/model';
import { ALL } from '../../components/node-config/scopes';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import type { INodeConfigFormHandle } from '../../components/node-config/NodeConfigForm';
import type { SignInAllowed } from '../../components/node-config/signIn';
import SignInControl from '../../components/node-config/widgets/SignInControl';
import EnumWidget from '../../components/node-config/widgets/EnumWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { ToggleGroup } from '../../components/toggle-group/ToggleGroup';
import { commonStyles } from '../../themes/styles';

import type { CredentialScopes } from 'rocketride';

import { AllowedEditor } from './AllowedEditor';
import type { ConnectionPaneRequest, ConnectionTestTarget, IAgentConnectionsContext, IConnection, IConnectionRecord, IConnectionType, LevelRef } from './api';
import { ConnectionTestView } from './ConnectionTestView';
import { CREDENTIAL_MODE, CREDENTIAL_NAME_HINT, connectionNameFor, credentialNameProblem, credentialTypeLabel, errorMessage, modeTitle, withModes } from './connectionForm';
import { nameKey, ownerWords } from './connections';
import { CHANGED_ELSEWHERE, ONLY_YOURS, addLevels, allValuesQuestion, allowedAfterSignIn, allowsNothingQuestion, buildConnectionCreate, buildConnectionUpdate, changedElsewhere, chosenModeInline, configOfConnection, connectionDraftDirty, connectionPaneTitle, connectionStatusWords, declaredSecrets, deleteConfirmMessage, destinationRefusal, disableQuestion, disabledForViewer, keyAgainNotes, keyAgainRefusal, keptEdits, keyFieldPaths, leftModeSecrets, levelHeading, notAdvanced, levelKey, NO_MODE_SAVED, pointsToWords, providedForLabel, rangeProblem, removableSecretPaths, renameWarning, savedWithWarnings, scopesCopy, scopesEqual, sharedSentence, shownVerdict, signInPathOf, signInPaths, signInTypeOf, startingLevel, startingScopes, statesNoMode, testVerb, withoutFields, withoutTypedSecrets } from './model';
import type { IKeyAgainRefusal, ITestRun } from './model';
import type { AgentConnectionsStore, IStoreActions } from './store';
import { TypeTile } from './TypeTile';
import { realmConnectionsStore } from './useConnections';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The name field's element id. */
const NAME_ID = 'rr-connection-name';

/** The "Provided for" field's element id. */
const OWNER_ID = 'rr-connection-owner';

/** The name hint of an override: the name is what makes it one. */
export const OVERRIDE_NAME_HINT = 'Same name: that is what makes it an override.';

/** The pane's width; stacked over a node panel, the shell widens the one below by its sliver. */
export const RECORD_PANEL_WIDTH = 460;

/** The narrowest the pane may be dragged: one column of fields still reads at this width. */
const PANE_MIN_WIDTH = 280;

/** More levels than this draw "Provided for" as a select instead of a switch, so a narrow pane holds it. */
const SWITCH_MAX_LEVELS = 3;

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// A line of the body set apart below the one above it.
	block: {
		marginBottom: 14,
	} as CSSProperties,

	// The test verb and its outcome; wraps in a narrow pane.
	testRow: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 10,
		marginBottom: 14,
	} as CSSProperties,

	// Why Test waits: the saved connection is what it checks.
	testHint: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// Space above a banner in the body.
	bannerGap: {
		marginTop: 12,
	} as CSSProperties,

	// The footer's verbs; they wrap in a narrow pane.
	footer: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		justifyContent: 'flex-end',
		gap: 8,
		width: '100%',
	} as CSSProperties,

	// The verb at the footer's left edge.
	footerLeft: {
		marginRight: 'auto',
	} as CSSProperties,

	// More than one verb at the left edge (Delete, Disable or Enable); they wrap in a narrow pane.
	footerVerbs: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 8,
	} as CSSProperties,

	// The loading or missing state's words.
	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// The footer's question before saving a setting that allows nothing.
	question: {
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link ConnectionPane}. */
export interface IConnectionPaneProps {
	/** Which screen to open; null: closed. */
	request: ConnectionPaneRequest | null;
	/** Closes the pane. */
	onClose(): void;
	/** A connection was created, overridden or edited. */
	onSaved?(connection: IConnection, request: ConnectionPaneRequest): void;
	/** A connection was deleted. */
	onDeleted?(connection: IConnection): void;
}

/** Props for {@link ConnectionPaneOver}: the pane over a given store. */
export interface IConnectionPaneOverProps extends IConnectionPaneProps {
	/** The store it reads and changes. */
	store: AgentConnectionsStore;
}

/** The mode a request opens, as the pane draws it: an edit of a connection the person may not change is a view. */
type PaneMode = ConnectionPaneRequest['mode'];

/** Which confirmation is up. */
type Confirm = 'discard' | 'delete' | null;

// =============================================================================
// THE PANE
// =============================================================================

/**
 * The one connection screen, over the realm's connections.
 *
 * @param props - {@link IConnectionPaneProps}.
 * @returns The pane, or nothing while closed.
 */
export function ConnectionPane(props: IConnectionPaneProps): ReactElement {
	return <ConnectionPaneOver {...props} store={realmConnectionsStore()} />;
}

/**
 * The connection screen over a given store: the realm's for the hosts, an
 * in-memory one for tests.
 *
 * @param props - {@link IConnectionPaneOverProps}.
 * @returns The pane, or nothing while closed.
 */
export function ConnectionPaneOver({ store, request, onClose, onSaved, onDeleted }: IConnectionPaneOverProps): ReactElement {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
	// The request shown: the one given, until "Override with my own…" turns a view into an override
	const [shown, setShown] = useState<{ given: ConnectionPaneRequest | null; now: ConnectionPaneRequest | null }>({ given: request, now: request });
	if (shown.given !== request) setShown({ given: request, now: request });
	const now = shown.given === request ? shown.now : request;
	if (!now) return <></>;

	// Nothing read yet, or nothing to read from: the pane says so
	const data = state.data;
	if (!data) {
		const words = state.phase === 'offline' ? 'Not connected to a RocketRide server.' : state.phase === 'error' ? `Could not load the connections: ${state.error ?? ''}` : 'Loading…';
		return (
			<DetailPanel open contained onClose={onClose} title="Connection" width={RECORD_PANEL_WIDTH} minWidth={PANE_MIN_WIDTH}>
				<span style={styles.muted}>{words}</span>
			</DetailPanel>
		);
	}

	// The connection the request names, and its type
	const source = 'connectionId' in now ? data.connections.find((connection) => connection.id === now.connectionId) : undefined;
	if ('connectionId' in now && !source) {
		return (
			<DetailPanel open contained onClose={onClose} title="Connection" width={RECORD_PANEL_WIDTH} minWidth={PANE_MIN_WIDTH}>
				<Banner variant="warning">This connection is no longer available to you.</Banner>
			</DetailPanel>
		);
	}
	const typeName = now.mode === 'add' ? now.type : source!.type;
	const type = data.types.find((candidate) => candidate.type === typeName) ?? { type: typeName, label: credentialTypeLabel(typeName), standardName: null, fields: null };
	const mode: PaneMode = now.mode === 'edit' && !source!.canEdit ? 'view' : now.mode;

	return (
		<PaneForm
			key={`${mode}-${typeName}-${source?.id ?? ''}`}
			mode={mode}
			request={now}
			type={type}
			source={source}
			context={data.context}
			connections={data.connections}
			actions={store.actions}
			onClose={onClose}
			onSaved={onSaved}
			onDeleted={onDeleted}
			onOverride={(connectionId) => setShown({ given: request, now: { mode: 'override', connectionId, ...(now.service ? { service: now.service } : {}), ...(now.full ? { full: true } : {}) } })}
		/>
	);
}

// =============================================================================
// THE FORM
// =============================================================================

/** Props for {@link PaneForm}. */
interface IPaneFormProps {
	/** The mode drawn. */
	mode: PaneMode;
	/** The request it answers (handed to onSaved). */
	request: ConnectionPaneRequest;
	/** The connection's type. */
	type: IConnectionType;
	/** The connection viewed, edited or overridden. */
	source?: IConnectionRecord;
	/** The caller. */
	context: IAgentConnectionsContext;
	/** The connections the caller can see. */
	connections: IConnectionRecord[];
	/** The store's operations. */
	actions: IStoreActions;
	/** Closes the pane. */
	onClose: () => void;
	/** A connection was created, overridden or edited. */
	onSaved?: (connection: IConnection, request: ConnectionPaneRequest) => void;
	/** A connection was deleted. */
	onDeleted?: (connection: IConnection) => void;
	/** "Override with my own…" was chosen. */
	onOverride: (connectionId: string) => void;
}

/**
 * What a connection allows, as the sign-in asks for it: its lists and `'*'`
 * (a sign-in setting holds no range).
 *
 * @param scopes - What it allows.
 * @returns The sign-in's view of it.
 */
function signInAllowed(scopes: CredentialScopes): SignInAllowed {
	return Object.fromEntries(Object.entries(scopes).filter((entry): entry is [string, '*' | string[]] => entry[1] === '*' || Array.isArray(entry[1])));
}

/**
 * The connection available to the person under a name of a type, if any.
 *
 * @param connections - The connections the caller can see.
 * @param type - The type.
 * @param name - The name.
 * @returns The connection the name finds for them.
 */
function availableNamed(connections: readonly IConnection[], type: string, name: string): IConnection | undefined {
	const key = nameKey(name);
	return connections.find((connection) => connection.used && connection.type === type && nameKey(connection.name) === key);
}

/**
 * The connection a name finds once one of the person's own (or a team's) is
 * gone: the next level's of that type and name.
 *
 * @param source - The connection being deleted.
 * @param connections - The connections the caller can see.
 * @param ctx - The caller.
 * @returns That connection, if any.
 */
function nextBelow(source: IConnection, connections: readonly IConnection[], ctx: IAgentConnectionsContext): IConnection | undefined {
	if (source.level.kind === 'org') return undefined;
	const key = nameKey(source.name);
	const same = connections.filter((connection) => connection.id !== source.id && connection.type === source.type && nameKey(connection.name) === key);
	const team = source.level.kind === 'user' ? same.find((connection) => connection.level.kind === 'team' && connection.level.teamId === ctx.homeTeam?.id) : undefined;
	return team ?? same.find((connection) => connection.level.kind === 'org');
}

/**
 * The pane's form for one mode, one type and one connection.
 *
 * @param props - {@link IPaneFormProps}.
 * @returns The pane.
 */
function PaneForm({ mode, request, type, source, context: ctx, connections, actions, onClose, onSaved, onDeleted, onOverride }: IPaneFormProps): ReactElement {
	const formRef = useRef<INodeConfigFormHandle | null>(null);
	// An add started from a node that takes only some credential modes offers those alone
	const modes = mode === 'add' && request.mode === 'add' ? request.credentialModes : undefined;
	const fields = useMemo(() => withModes(type.fields, modes), [type.fields, modes]);
	const viewing = mode === 'view';
	const adding = mode === 'add' || mode === 'override';
	// The connection a save changes (edit only)
	const editingSource = mode === 'edit' ? source : undefined;

	// The name offered when adding: the request's, else the standard name (with the mode's title, for a node of one
	// mode: `connectionNameFor`) unless one of that name is already available
	const standard = connectionNameFor(type, modes) ?? '';
	const taken = mode === 'add' && !(request.mode === 'add' && request.name) && standard ? availableNamed(connections, type.type, standard) : undefined;
	const offeredName = mode === 'add' ? (request.mode === 'add' && request.name ? request.name : taken ? '' : standard) : (source?.name ?? '');

	// Whose it will be: an add starts on the level the request provides for, when the person may create there, else
	// their own (the switch moves it); an override is their own; else its owner's
	const levels = mode === 'add' ? addLevels(ctx) : [];
	const [level, setLevel] = useState<LevelRef>(mode === 'add' ? startingLevel(request, ctx) : mode === 'override' ? { kind: 'user' } : source!.level);

	// The baseline the form opened with (moved by a save that keeps the pane open): what a connection allows is
	// the source's (an override copies it), else what the type starts a new one with
	const [baseline, setBaseline] = useState(() => ({ name: offeredName, config: configOfConnection(source, fields), connection: editingSource, allowed: source ? scopesCopy(source.scopes) : startingScopes(type.scopes ?? []) }));
	const [name, setName] = useState(baseline.name);
	const [nameTouched, setNameTouched] = useState(false);
	const [config, setConfig] = useState<IConfigTree>(baseline.config);
	// The secrets the form holds once the person cleared one (Remove, Disconnect); null until then
	const [draftHeld, setDraftHeld] = useState<readonly string[] | null>(null);
	// The held optional secrets the person removed in this draft, kept as asked; cleared with the draft
	const [requested, setRequested] = useState<readonly string[]>([]);
	const resetDraft = (): void => {
		setDraftHeld(null);
		setRequested([]);
	};
	const [formEpoch, setFormEpoch] = useState(0);
	// The secret fields the server says it holds (`get`), read when an edit opens and after each save
	const [heldKnown, setHeldKnown] = useState<readonly string[] | undefined>(undefined);
	const [heldEpoch, setHeldEpoch] = useState(0);
	// The secret fields a save confirmed removed, until a read says what is held
	const [clearedSaved, setClearedSaved] = useState<readonly string[]>([]);

	// What is happening, and what came back
	const [busy, setBusy] = useState<'saving' | 'testing' | 'deleting' | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [tested, setTested] = useState<ITestRun | null>(null);
	const [confirm, setConfirm] = useState<Confirm>(null);
	const [refused, setRefused] = useState<IKeyAgainRefusal | null>(null);
	const [pointsTo, setPointsTo] = useState('');
	const [warnings, setWarnings] = useState<readonly string[]>([]);
	// A connection just added with warnings: the pane stays to show them until Done hands it on
	const [added, setAdded] = useState<IConnection | null>(null);
	// The fields Add or Save held while the footer asks whether to save with a setting that allows nothing
	const [asking, setAsking] = useState<IConfigTree | null>(null);
	// Disable was pressed: the footer asks once, saying what it does
	const [disabling, setDisabling] = useState(false);
	// The text setting whose "All" was ticked over listed values: the footer asks before the list is discarded
	const [askingAll, setAskingAll] = useState<string | null>(null);
	// Whether every range the allowed editor holds can be saved: Save waits while one cannot
	const [allowedValid, setAllowedValid] = useState(true);
	// A save was refused: someone else saved the connection since this form loaded it
	const [stale, setStale] = useState(false);
	// Nothing changes while a save waits for its question's answer: "Save anyway" saves what was asked about
	const locked = viewing || busy !== null || added !== null || asking !== null;

	// The fields render through the node-config form as a schema of their own
	// A sign-in connection's grant (top level, or in its sign-in credential mode) is the sign-in control's, never an
	// input of the form
	const signIn = signInTypeOf(type);
	const schema = useMemo((): INodeSchema => ({ properties: withoutFields(fields ?? [], signIn ? signInPaths(fields) : []) }), [fields, signIn]);
	// The sign-in field of the credential mode chosen (`user.grant`), else of a type without modes; null when the
	// mode chosen signs in to nothing (a service account's key, an API key)
	const signInPath = signIn ? signInPathOf(fields, config) : null;
	// Opened from a need, an add shows the key first and keeps the rest under one closed "More options"
	const short = adding && !request.full;
	const [more, setMore] = useState(false);
	const parts = useMemo(() => {
		if (!short) return null;
		// The mode's selector and the chosen mode's key on top; every other field, of any mode, under More options
		const top = keyFieldPaths(schema.properties, config);
		// Drawn under the pane's own More options, a field its type marks advanced is drawn in place, never under a
		// second one; the chosen mode's fields are drawn there by their own paths, its selector being drawn on top
		return { top, rest: new Set(flattenLeaves(schema.properties).map(({ path }) => path).filter((path) => !top.has(path))), schema: { properties: notAdvanced(chosenModeInline(schema.properties, config)) } as INodeSchema };
	}, [short, schema, config]);
	// A sign-in's grant, once the person signed in here; what the connection allows as the allowed part holds it
	const [grant, setGrant] = useState<string | undefined>(undefined);
	const [allowed, setAllowed] = useState<CredentialScopes>(() => scopesCopy(baseline.allowed));
	const allowedChanged = !scopesEqual(allowed, baseline.allowed);
	// Closed under More options, the allowed editor is not drawn and holds no draft: the ranges kept are what a save sends
	const allowedSavable = short && !more ? (type.scopes ?? []).every((scope) => scope.kind !== 'number' || rangeProblem(scope, allowed[scope.field]) === null) : allowedValid;
	// What it holds as the form shows it: nothing for a new one, the server's answer once read, else the type's declared secrets
	const declared = useMemo(() => declaredSecrets(fields), [fields]);
	const baseHeld = useMemo(() => {
		if (adding) return [] as string[];
		if (heldKnown) return [...heldKnown];
		return declared.filter((path) => !clearedSaved.includes(path));
	}, [adding, heldKnown, clearedSaved, declared]);
	const dirty = !viewing && (grant !== undefined || allowedChanged || connectionDraftDirty(name, config, baseline.name, baseline.config, draftHeld ?? undefined, baseHeld));
	const verdict = shownVerdict(tested, config, baseline);
	const testable = testVerb(mode === 'edit', dirty);
	const nameProblem = !viewing && mode !== 'override' && (nameTouched || name.length > 0) ? credentialNameProblem(name) : null;
	const current = baseline.connection;

	// Read which secret fields it holds: on opening an edit, and again after each save
	const heldOf = useRef(actions.held);
	heldOf.current = actions.held;
	const currentId = current?.id;
	useEffect(() => {
		if (!currentId) return;
		let live = true;
		heldOf.current(currentId).then(
			(answer) => {
				if (!live) return;
				setHeldKnown(answer.secretFieldsHeld);
				if (answer.secretFieldsHeld) setClearedSaved([]);
			},
			() => {
				if (live) setHeldKnown(undefined);
			}
		);
		return () => {
			live = false;
		};
	}, [currentId, heldEpoch]);

	const removable = useMemo(() => (current ? removableSecretPaths(fields, config, heldKnown) : []), [current, fields, config, heldKnown]);
	const removed = useMemo(() => (draftHeld !== null ? requested.filter((path) => !draftHeld.includes(path)) : []), [draftHeld, requested]);
	// A move to another credential mode removes the held secrets the new mode does not reach (the server refuses a
	// connection holding a field of another mode)
	const leaving = useMemo(() => (current ? leftModeSecrets(current, fields, config, baseHeld) : []), [current, fields, config, baseHeld]);
	const clearing = useMemo(() => [...new Set([...removed, ...leaving])], [removed, leaving]);
	const sending = useMemo(() => [...(type.sendingFields ?? []), ...(refused?.paths ?? [])], [type, refused]);
	const removedOnSave = useMemo(() => {
		if (!current || clearing.length === 0) return clearing;
		try {
			return buildConnectionUpdate(current, name, fields, config, sending, clearing)?.clearSecretFields ?? [];
		} catch {
			return clearing;
		}
	}, [current, name, fields, config, sending, clearing]);
	// Saved before its type had credential modes: it states none, and is saved again with the one shown
	const unstated = mode === 'edit' && current !== undefined && statesNoMode(current, fields);
	const heldForForm = draftHeld ?? baseHeld;
	// Signed in: a grant got here, or one the mode chosen holds on a connection that is not signed out
	const signedIn = grant !== undefined || (signInPath !== null && source !== undefined && !adding && source.status !== 'auth_required' && heldForForm.includes(signInPath));
	// A sign-in is saved once the person has signed in: a new one, or one moved to a sign-in mode it holds no grant in
	const needsSignIn = signInPath !== null && grant === undefined && (adding || !heldForForm.includes(signInPath));

	/**
	 * The form's held list after the person cleared one: the draft, and the
	 * removable ones it no longer holds kept as removals.
	 *
	 * @param next - The secrets the form holds now.
	 */
	const handleHeldChange = (next: readonly string[]): void => {
		const shownHeld = heldForForm ?? [];
		setRequested((was) => [...new Set([...was.filter((path) => !next.includes(path)), ...shownHeld.filter((path) => !next.includes(path) && removable.includes(path))])]);
		setDraftHeld(next);
	};
	const removedTitles = useMemo(() => {
		// A field of the mode left is named with that mode's title: the new mode may hold one of the same title
		const titles = new Map(
			flattenLeaves(fields ?? []).map((entry) => {
				const title = typeof entry.property.title === 'string' ? entry.property.title : entry.path;
				const ofMode = leaving.includes(entry.path) ? modeTitle(fields, entry.under.find(([selector]) => selector === CREDENTIAL_MODE)?.[1]) : null;
				return [entry.path, ofMode ? `${title} (${ofMode})` : title];
			})
		);
		return removedOnSave.map((path) => titles.get(path) ?? path);
	}, [removedOnSave, leaving, fields]);
	const notes = useMemo(() => (current ? keyAgainNotes(current, fields, config, sending, refused?.sentence) : {}), [current, fields, config, sending, refused]);

	/**
	 * Loads the connection again after the server refused where its key would
	 * go, and says where it points now; the typed key goes.
	 *
	 * @param connectionId - The connection.
	 */
	const reloadAfterRefusal = async (connectionId: string): Promise<void> => {
		let fresh: IConnectionRecord | undefined;
		try {
			fresh = await actions.refresh(connectionId);
		} catch {
			fresh = undefined;
		}
		if (!fresh) {
			setConfig((was) => withoutTypedSecrets(fields, was));
			return;
		}
		const freshConfig = configOfConnection(fresh, fields);
		setBaseline({ name: fresh.name, config: freshConfig, connection: fresh, allowed: scopesCopy(fresh.scopes) });
		if (draftHeld !== null) setFormEpoch((epoch) => epoch + 1);
		resetDraft();
		setName(fresh.name);
		setConfig(freshConfig);
		setAllowed(scopesCopy(fresh.scopes));
		setRefused(null);
		setPointsTo(pointsToWords(fresh, fields, type.sendingFields ?? []));
	};

	/**
	 * Reload, after a save someone else's save refused: the connection as saved
	 * now becomes the baseline, and what the person changed is kept over it.
	 */
	const handleReload = async (): Promise<void> => {
		if (!current || busy) return;
		setBusy('saving');
		try {
			const fresh = await actions.refresh(current.id);
			if (!fresh) {
				setError('This connection is no longer available to you.');
				return;
			}
			const freshConfig = configOfConnection(fresh, fields);
			setName((was) => (was !== baseline.name ? was : fresh.name));
			setConfig((was) => keptEdits(baseline.config, was, freshConfig));
			setAllowed((was) => keptEdits(baseline.allowed, was, scopesCopy(fresh.scopes)));
			setBaseline({ name: fresh.name, config: freshConfig, connection: fresh, allowed: scopesCopy(fresh.scopes) });
			setHeldEpoch((epoch) => epoch + 1);
			setStale(false);
		} catch (caught) {
			setError(errorMessage(caught));
		} finally {
			setBusy(null);
		}
	};

	/**
	 * Commits the validated values: adds (then hands the connection on and
	 * closes) or saves (hands it on; the pane stays open, clean).
	 *
	 * @param submitted - The fields' config, validated by the form.
	 */
	const persist = async (submitted: IConfigTree, anyway = false): Promise<void> => {
		if (viewing || busy || needsSignIn || added) return;
		if (mode !== 'override' && credentialNameProblem(name) !== null) return;
		// A setting that allows nothing: asked once, in the footer, before anything is sent
		if (!anyway && allowsNothingQuestion(type.scopes, allowed) !== null) {
			setAsking(submitted);
			return;
		}
		setAsking(null);
		setBusy('saving');
		setError(null);
		setWarnings([]);
		// A sign-in carries its grant under the sign-in field of the mode the form saves
		const grantPath = signIn ? signInPathOf(fields, submitted) : null;
		const signedInHere = grantPath !== null && grant !== undefined;
		try {
			if (adding) {
				// Step 1 (add, override): create at the level chosen; an override is the person's own, under the same name
				if (!fields) return;
				// What it allows goes as the allowed part holds it (an override starts from the source's map)
				const built = { ...buildConnectionCreate(type.type, level, mode === 'override' ? source!.name : name, fields, submitted), scopes: scopesCopy(allowed) };
				// A sign-in carries its grant
				const input = signedInHere ? { ...built, secretFields: { ...built.secretFields, [grantPath]: grant } } : built;
				const created = await actions.create(input);
				if (created.warnings?.length) {
					setAdded(created);
					setWarnings(created.warnings);
					return;
				}
				onSaved?.(created, request);
				onClose();
				return;
			}
			// Step 1 (edit): only what changed, the key with a move of where it goes; a move to another credential mode
			// removes the held secrets the new mode does not reach
			if (!current) return;
			const built = buildConnectionUpdate(current, name, fields, submitted, sending, [...removed, ...leftModeSecrets(current, fields, submitted, baseHeld)]);
			// What it allows, the whole map, when it changed or a sign-in brought what the grant covers
			const withAllowed = allowedChanged || signedInHere ? { ...(built ?? {}), scopes: scopesCopy(allowed) } : built;
			// Signed in again: the new grant (the server makes a signed-out connection active when it stores one)
			const changes = signedInHere ? { ...withAllowed, secretFields: { ...(built?.secretFields ?? {}), [grantPath]: grant } } : withAllowed;
			// The revision the screen loaded rides along: the server refuses the save once someone else wrote it since
			const saved: IConnectionRecord = changes ? await actions.update(current.id, current.revision ? { ...changes, revision: current.revision } : changes) : current;
			setWarnings(changes ? (saved.warnings ?? []) : []);
			// Step 2: the saved state is the new baseline, so the form is clean and stays open
			const savedConfig = configOfConnection(saved, fields);
			setBaseline({ name: saved.name, config: savedConfig, connection: saved, allowed: scopesCopy(saved.scopes) });
			const confirmed = changes?.clearSecretFields ?? [];
			const retyped = Object.keys(changes?.secretFields ?? {});
			if (confirmed.length > 0 || retyped.length > 0) setHeldKnown((known) => (known ? [...new Set([...known.filter((path) => !confirmed.includes(path)), ...retyped])] : known));
			if (confirmed.length > 0 || retyped.length > 0) setClearedSaved((was) => [...new Set([...was.filter((path) => !retyped.includes(path)), ...confirmed])]);
			if (draftHeld !== null || retyped.length > 0) setFormEpoch((epoch) => epoch + 1);
			setHeldEpoch((epoch) => epoch + 1);
			resetDraft();
			setName(saved.name);
			setConfig(savedConfig);
			setRefused(null);
			setPointsTo('');
			setGrant(undefined);
			setAllowed(scopesCopy(saved.scopes));
			if (changes) onSaved?.(saved, request);
		} catch (caught) {
			// Saved by someone else since the form loaded: said, with Reload; nothing typed is lost
			if (current && changedElsewhere(caught)) {
				setStale(true);
				return;
			}
			// A refused destination (moved since the form loaded): load it again, say where it points
			const elsewhere = current ? destinationRefusal(caught) : null;
			if (elsewhere !== null && current) {
				await reloadAfterRefusal(current.id);
				setError(elsewhere);
				return;
			}
			const refusal = keyAgainRefusal(caught);
			if (refusal) setRefused(refusal);
			setError(errorMessage(caught));
		} finally {
			setBusy(null);
		}
	};

	/** Save / Add: the name and the fields validate together; the form calls persist when its fields pass. */
	const handleSave = (): void => {
		setNameTouched(true);
		if (short && mode === 'add' && credentialNameProblem(name) !== null) setMore(true);
		if (!fields) {
			void persist(config);
			return;
		}
		formRef.current?.submit();
	};

	/**
	 * A submit the form refused: a problem in a field under More options opens it.
	 *
	 * @param problems - What the form found.
	 */
	const handleFormError = (problems: readonly IConfigProblem[]): void => {
		if (parts && problems.some((problem) => parts.rest.has(problem.path))) setMore(true);
	};

	/** Test: a saved connection by id while the form is unchanged, a new one by what is typed. */
	const handleTest = async (): Promise<void> => {
		if (busy || !testable.enabled) return;
		setBusy('testing');
		setTested(null);
		const against = { config, baseline };
		try {
			const saved = current ?? added;
			const target: ConnectionTestTarget = saved ? { connectionId: saved.id } : { input: buildConnectionCreate(type.type, level, name, fields ?? [], config) };
			setTested({ result: await actions.test(target), ...against });
		} catch (caught) {
			setTested({ result: { ok: false, message: errorMessage(caught) }, ...against });
		} finally {
			setBusy(null);
		}
	};

	/**
	 * Enable, or Disable after its question: only the status is sent; the
	 * saved connection is the new baseline's, and the form keeps any edit.
	 *
	 * @param status - The status to set.
	 */
	const handleStatus = async (status: 'active' | 'disabled'): Promise<void> => {
		if (!current || busy) return;
		setDisabling(false);
		setBusy('saving');
		setError(null);
		try {
			// The revision the screen loaded rides along, as a save's does
			const saved = await actions.update(current.id, current.revision ? { status, revision: current.revision } : { status });
			setBaseline((was) => ({ ...was, connection: saved }));
			onSaved?.(saved, request);
		} catch (caught) {
			// Saved by someone else since the screen loaded: said, with Reload
			if (changedElsewhere(caught)) {
				setStale(true);
				return;
			}
			setError(errorMessage(caught));
		} finally {
			setBusy(null);
		}
	};

	/** Delete, after its confirmation: hands the connection on and closes. */
	const handleDelete = async (): Promise<void> => {
		if (!current) return;
		setConfirm(null);
		setBusy('deleting');
		setError(null);
		try {
			await actions.remove(current.id);
			onDeleted?.(current);
			onClose();
		} catch (caught) {
			setError(errorMessage(caught));
			setBusy(null);
		}
	};

	/**
	 * "Provided for" moved: whose the new connection will be.
	 *
	 * @param key - The level's key.
	 */
	const handleOwner = (key: string): void => {
		const next = levels.find((candidate) => levelKey(candidate) === key);
		if (next) setLevel(next);
	};

	/** Cancel: a dirty form asks first. */
	const handleCancel = (): void => {
		if (busy) return;
		if (dirty) setConfirm('discard');
		else onClose();
	};

	/** Done, once added with warnings: hands the connection on and closes. */
	const handleDone = (): void => {
		if (added) onSaved?.(added, request);
		onClose();
	};

	// --- What the body says ---
	const shared = !viewing && (adding || source?.canEdit) ? sharedSentence(level, ctx) : null;
	const renamed = mode === 'edit' && current && nameKey(name) !== nameKey(current.name) && name.trim().length > 0 ? renameWarning(current.name) : null;
	const takenHint = taken ? (taken.level.kind === 'user' ? `You already have a connection named ${taken.name}.` : `${taken.name} (${ownerWords(taken)}) is available to you. A connection of yours named ${taken.name} would be used in its place.`) : null;
	const nameHint = mode === 'override' ? OVERRIDE_NAME_HINT : CREDENTIAL_NAME_HINT;
	const primary = adding ? 'Add connection' : dirty || unstated ? 'Save' : null;
	// Its status when not active, as saved: the one edited, else the one viewed; who can enable it for a viewer
	const shownConnection = adding ? undefined : (current ?? source);
	const statusWords = shownConnection ? connectionStatusWords(shownConnection) : null;
	const statusBanner = statusWords && viewing && shownConnection!.status === 'disabled' ? disabledForViewer(shownConnection!) : statusWords;
	// Whom it is for: a choice when adding at more than one level, one line when only the person's own, else who
	// provides it; nothing on the open-source server, which has one person
	const openSource = ctx.openSource === true;
	const onlyYours = adding && levels.length <= 1 && !openSource;
	const ownerShown = !openSource && !(adding && levels.length <= 1);
	// Short, the name waits under More options unless the person must choose one
	const nameOnTop = !short || offeredName === '';

	// --- Footer ---
	const question = asking ? allowsNothingQuestion(type.scopes, allowed) : null;
	const askedScope = askingAll !== null ? type.scopes?.find((scope) => scope.field === askingAll) : undefined;
	const askedEntry = askedScope ? allowed[askedScope.field] : undefined;
	const allQuestion = askedScope ? allValuesQuestion(askedScope, (Array.isArray(askedEntry) ? askedEntry : []).filter((row) => row.trim() !== '').length) : null;
	const footer = askedScope && allQuestion ? (
		<div style={styles.footer}>
			<span style={{ ...styles.footerLeft, ...styles.question }}>{allQuestion}</span>
			<Button variant="ghost" small onClick={() => setAskingAll(null)}>
				Go back
			</Button>
			<Button
				variant="primary"
				small
				onClick={() => {
					setAllowed((was) => ({ ...was, [askedScope.field]: [ALL] }));
					setAskingAll(null);
				}}
			>
				Allow all
			</Button>
		</div>
	) : disabling && current ? (
		<div style={styles.footer}>
			<span style={{ ...styles.footerLeft, ...styles.question }}>{disableQuestion(current.name)}</span>
			<Button variant="ghost" small onClick={() => setDisabling(false)}>
				Go back
			</Button>
			<Button variant="danger" small onClick={() => void handleStatus('disabled')}>
				Disable
			</Button>
		</div>
	) : asking && question ? (
		<div style={styles.footer}>
			<span style={{ ...styles.footerLeft, ...styles.question }}>{question}</span>
			<Button variant="ghost" small onClick={() => setAsking(null)}>
				Go back
			</Button>
			<Button variant="primary" small onClick={() => void persist(asking, true)}>
				Save anyway
			</Button>
		</div>
	) : added ? (
		<div style={styles.footer}>
			<Button variant="primary" small onClick={handleDone}>
				Done
			</Button>
		</div>
	) : viewing ? (
		<div style={styles.footer}>
			{source && source.level.kind !== 'user' && (
				<span style={styles.footerLeft}>
					<Button variant="secondary" small onClick={() => onOverride(source.id)}>
						Override with my own…
					</Button>
				</span>
			)}
			<Button variant="ghost" small onClick={onClose}>
				Close
			</Button>
		</div>
	) : (
		<div style={styles.footer}>
			{mode === 'edit' && (
				<span style={{ ...styles.footerLeft, ...styles.footerVerbs }}>
					<Button variant="danger" small disabled={busy !== null} onClick={() => setConfirm('delete')}>
						Delete
					</Button>
					{current?.status === 'active' && (
						<Button variant="secondary" small disabled={busy !== null} onClick={() => setDisabling(true)}>
							Disable
						</Button>
					)}
					{current?.status === 'disabled' && (
						<Button variant="secondary" small disabled={busy !== null} onClick={() => void handleStatus('active')}>
							Enable
						</Button>
					)}
				</span>
			)}
			{primary && (
				<Button variant="primary" small disabled={busy !== null || needsSignIn || (adding && !fields) || !allowedSavable} onClick={handleSave}>
					{busy === 'saving' ? 'Saving…' : primary}
				</Button>
			)}
			<Button variant="ghost" small disabled={busy !== null} onClick={handleCancel}>
				Cancel
			</Button>
		</div>
	);

	// --- The parts a short screen keeps under More options ---
	const nameBlock = (
		<>
			<PropertyField id={NAME_ID} title="Name" description={nameHint} required={!viewing} error={nameProblem}>
				<InputField id={NAME_ID} value={name} disabled={locked} readOnly={viewing || mode === 'override'} invalid={!!nameProblem} aria-describedby={nameProblem ? `${NAME_ID}-error ${NAME_ID}-help` : `${NAME_ID}-help`} data-rr-autofocus={(mode === 'add' && !short) || undefined} onChange={(event) => setName(event.target.value)} />
			</PropertyField>
			{takenHint && (
				<div style={styles.block}>
					<Banner variant="info">{takenHint}</Banner>
				</div>
			)}
			{renamed && (
				<div style={styles.block}>
					<Banner variant="warning">{renamed}</Banner>
				</div>
			)}
		</>
	);

	// Whose it is: a choice when adding at more than one level, else who provides it
	const ownerBlock = (
		<PropertyField id={OWNER_ID} title="Provided for">
			{levels.length > 1 && levels.length <= SWITCH_MAX_LEVELS ? (
				<ToggleGroup options={levels.map((candidate) => ({ id: levelKey(candidate), label: providedForLabel(candidate, ctx) }))} value={levelKey(level)} onChange={handleOwner} disabled={locked} aria-label="Provided for" />
			) : levels.length > SWITCH_MAX_LEVELS ? (
				<EnumWidget id={OWNER_ID} options={levels.map((candidate): [unknown, string] => [levelKey(candidate), providedForLabel(candidate, ctx)])} value={levelKey(level)} required disabled={locked} onChange={(value) => handleOwner(String(value))} />
			) : (
				<InputField id={OWNER_ID} value={providedForLabel(level, ctx)} readOnly disabled />
			)}
		</PropertyField>
	);

	// What it allows, one field per setting its type narrows; for a sign-in, what the grant asks for and covers
	const allowedBlock = type.scopes && type.scopes.length > 0 && <AllowedEditor scopes={type.scopes} value={allowed} saved={baseline.allowed} from={request.service} onChange={setAllowed} onAskAll={setAskingAll} onValidChange={setAllowedValid} readOnly={viewing} disabled={locked || askingAll !== null} />;

	return (
		<>
			<DetailPanel
				open
				contained
				onClose={added ? handleDone : onClose}
				avatar={<TypeTile label={type.label} type={type.type} size={28} />}
				title={connectionPaneTitle(mode, type.label, source)}
				subtitle={openSource ? type.label : `${type.label} · for ${levelHeading(level, ctx)}`}
				width={RECORD_PANEL_WIDTH}
				minWidth={PANE_MIN_WIDTH}
				dirty={dirty && !added}
				busy={busy !== null}
				footer={footer}
			>
				{/* Not active: disabled (and, for a viewer, who can enable it) or signed out */}
				{statusBanner && (
					<div style={styles.block}>
						<Banner variant="warning">{statusBanner}</Banner>
					</div>
				)}

				{/* One that cannot be used: why, in the server's words, above its fields */}
				{source?.problem && (
					<div style={styles.block}>
						<Banner variant="warning">{source.problem}</Banner>
					</div>
				)}

				{/* Reloaded after a refused destination: where the key goes now, before it is entered again */}
				{pointsTo && (
					<div style={styles.block}>
						<Banner variant="warning">{pointsTo}</Banner>
					</div>
				)}

				{/* Someone else saved it since this form loaded it: Reload keeps what the person typed */}
				{stale && (
					<div style={styles.block}>
						<Banner variant="warning">
							{CHANGED_ELSEWHERE}{' '}
							<Button variant="secondary" small disabled={busy !== null} onClick={() => void handleReload()}>
								Reload
							</Button>
						</Banner>
					</div>
				)}

				{nameOnTop && nameBlock}
				{ownerShown && !short && ownerBlock}
				{shared && (
					<div style={styles.block}>
						<Banner variant="info">{shared}</Banner>
					</div>
				)}

				{/* Saved before its type had credential modes: it is saved again with the mode shown, Save offered at once */}
				{unstated && (
					<div style={styles.block}>
						<Banner variant="warning">{NO_MODE_SAVED}</Banner>
					</div>
				)}

				{/* Held secrets a save removes: the optional ones the person removed, undone in one step, and those of the
				    credential mode left, undone by choosing that mode again */}
				{removedOnSave.length > 0 && (
					<div style={styles.block}>
						<Banner variant="info">
							{`Removed when you save: ${removedTitles.join(', ')}. `}
							{removedOnSave.some((path) => removed.includes(path)) && (
								<Button
									variant="ghost"
									small
									disabled={locked}
									onClick={() => {
										resetDraft();
										setFormEpoch((epoch) => epoch + 1);
									}}
								>
									Undo
								</Button>
							)}
						</Banner>
					</div>
				)}

				{/* The type's own fields, generated from its property definitions */}
				{fields ? (
					<NodeConfigForm key={`${type.type}-${formEpoch}`} ref={formRef} schema={schema} config={config} onChange={setConfig} onSubmit={(values) => void persist(values)} nodeId={`connection-${type.type}`} disabled={locked} notes={notes} heldSecrets={heldForForm} onHeldSecretsChange={handleHeldChange} removableSecrets={removable} drawnElsewhere={parts?.rest} onError={handleFormError} />
				) : (
					<Banner variant="warning">The fields of a {type.label} connection are not available here yet.</Banner>
				)}

				{!short && allowedBlock}

				{/* A sign-in connection (in a credential mode that signs in): the sign-in asks the provider for exactly what it allows */}
				{signIn && signInPath !== null && (
					<div style={styles.block}>
						<SignInControl
							type={signIn}
							allowed={signInAllowed(allowed)}
							signedIn={signedIn}
							onSignedIn={(result) => {
								setGrant(result.grant);
								// Narrowed only where the grant covers less than was asked: "All" stays all, and every
								// setting the sign-in does not ask for is kept
								setAllowed((was) => allowedAfterSignIn(signIn, was, result.allowed));
							}}
							disabled={locked}
						/>
					</div>
				)}

				{/* Opened from a need: the name, whom it is for, the rarely used fields and what it allows, closed */}
				{short && (
					<div style={styles.block}>
						<Disclosure id="rr-connection-more" summary={MORE_OPTIONS} open={more} onToggle={setMore}>
							{more && (
								<>
									{!nameOnTop && nameBlock}
									{ownerShown && ownerBlock}
									{fields && parts && parts.rest.size > 0 && <NodeConfigForm key={`${type.type}-more-${formEpoch}`} schema={parts.schema} config={config} onChange={setConfig} onSubmit={() => undefined} nodeId={`connection-${type.type}`} disabled={locked} notes={notes} heldSecrets={heldForForm} onHeldSecretsChange={handleHeldChange} removableSecrets={removable} drawnElsewhere={parts.top} />}
									{allowedBlock}
								</>
							)}
						</Disclosure>
					</div>
				)}

				{/* Only the person's own: said once, not asked */}
				{onlyYours && <div style={{ ...styles.block, ...styles.muted }}>{ONLY_YOURS}</div>}

				{/* Test is a verb, not a field: it runs at once and changes nothing; a new one is checked when it is used */}
				{!viewing && !short && (
					<div style={styles.testRow}>
						<Button variant="secondary" small disabled={busy !== null || !testable.enabled} onClick={() => void handleTest()}>
							{busy === 'testing' ? 'Testing…' : 'Test connection'}
						</Button>
						{testable.hint && <span style={styles.testHint}>{testable.hint}</span>}
						{verdict && <ConnectionTestView typeLabel={type.label} result={verdict} />}
					</div>
				)}

				{error && (
					<div style={styles.bannerGap}>
						<Banner variant="error">{error}</Banner>
					</div>
				)}

				{warnings.length > 0 && (
					<div style={styles.bannerGap}>
						<Banner variant="warning">{savedWithWarnings(added !== null, warnings)}</Banner>
					</div>
				)}
			</DetailPanel>

			{/* The stock confirmations, above every panel */}
			{confirm === 'discard' && <ConfirmDialog title="Discard changes?" message="Your unsaved changes will be lost." confirmLabel="Discard" cancelLabel="Keep Editing" destructive onConfirm={onClose} onCancel={() => setConfirm(null)} />}
			{confirm === 'delete' && current && <ConfirmDialog title="Delete connection?" message={deleteConfirmMessage(current, nextBelow(current, connections, ctx))} confirmLabel="Delete" destructive onConfirm={() => void handleDelete()} onCancel={() => setConfirm(null)} />}
		</>
	);
}
