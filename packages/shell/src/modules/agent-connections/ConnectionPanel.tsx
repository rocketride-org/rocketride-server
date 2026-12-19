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
 * ConnectionPanel — the Add / Edit connection record panel (a contained
 * DetailPanel, per the style guide: records live in side panels, never in
 * centred modals).
 *
 * The fields are generated from the credential type's property definitions
 * by the node-config form itself, so a secret is masked with Replace, an enum
 * opens its branch's fields, an upload takes a key file and an `oauth2`
 * field is a sign-in button, exactly as in a node's configuration. "Test
 * connection" is a body verb. Adding, the panel says whose the connection
 * will be: for a team or workspace admin an owner switch (Me | My team | My
 * workspace) heads the form, the name starts as a suggestion the keyring
 * accepts, and the primary verb names the owner. Given `services` instead of
 * a type, its first field is the Service (the form's own select) and the
 * picked service's fields follow.
 * A connection that cannot be used (its `problem`, such as an address its
 * type no longer takes) says why above its fields; Delete is in the footer
 * as for any other.
 *
 * An edit that changes where a connection's key goes, or how safely (one of
 * its type's `sendingFields`: endpoint, region, host, port, TLS), needs the
 * key entered again: each secret field says so inline, and Save sends the key
 * with the move. Should the server still refuse the move without it, its
 * sentence shows there and in the error banner, and the edit stays. Every
 * key Save sends states where the person sees it go (`destination`); should
 * the server answer that the connection points elsewhere now (moved by
 * someone else since it loaded), the panel loads it again, says where it
 * points, shows the server's sentence, and the key is entered again.
 *
 * The footer contract: [Delete] on the left (edit only); [Save] / [Add
 * connection] appears on the first change, left of a stationary [Cancel]; a
 * dirty Cancel, X or Escape asks "Discard changes?"; Save commits and the
 * panel stays open; Delete is confirmed. After Add the new connection is
 * handed back (`onCreated`). An edit also says whether the connection is its
 * owner's default for its type (with "Make it the default" when it is not)
 * and which uses resolve to it.
 */

import { CSSProperties, ReactElement, useEffect, useMemo, useRef, useState } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { flattenLeaves } from '../../components/node-config/model';
import type { IConfigTree, INodeSchema } from '../../components/node-config/model';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import type { INodeConfigFormHandle } from '../../components/node-config/NodeConfigForm';
import { OAuthEnvProvider } from '../../components/node-config/OAuthEnvContext';
import type { IOAuthEnv } from '../../components/node-config/OAuthEnvContext';
import { ToggleGroup } from '../../components/toggle-group/ToggleGroup';
import BooleanWidget from '../../components/node-config/widgets/BooleanWidget';
import EnumWidget from '../../components/node-config/widgets/EnumWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { commonStyles } from '../../themes/styles';

import { ConnectionTestView } from './ConnectionTestView';
import { CREDENTIAL_NAME_HINT, credentialNamePlaceholder, credentialNameProblem, errorMessage, signInRequired } from './connectionForm';
import type { ConnectionTestTarget, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput, LevelRef } from './api';
import { buildConnectionCreate, buildConnectionUpdate, configOfConnection, connectionDraftDirty, connectionPanelTitle, deleteConfirmMessage, destinationRefusal, everyScopeHelp, everyScopeLabel, footerVerbs, formFieldsFor, keptScopes, keyAgainNotes, keyAgainRefusal, levelHeading, levelKey, pointsToWords, removableSecretPaths, savedWithWarnings, scopeChoiceOf, scopeWordsOf, shownVerdict, testVerb, withoutTypedSecrets, withScopeChoice } from './model';
import type { IKeyAgainRefusal, ITestRun, ScopeChoice } from './model';
import { TypeTile } from './TypeTile';
import { addLevelLabel, addVerb } from './view';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The name field's element id. */
const NAME_ID = 'rr-connection-name';

/** The Service field's element id (adding from the Connections landing). */
const SERVICE_ID = 'rr-connection-service';

/** The owner switch's element id (adding, for an admin). */
const OWNER_ID = 'rr-connection-owner';

/** The reach's on/off control's element id (a storage type: every bucket in the account). */
const EVERY_SCOPE_ID = 'rr-connection-every-scope';

/** The tile's word before a service is picked. */
const NEW_CONNECTION_LABEL = 'Connection';

/** No OAuth environment: a sign-in's grant returns to a node, not to this panel, so its button renders disabled. */
const NO_OAUTH: IOAuthEnv = { oauth2RootUrl: '', oauthReturnUrl: '' };

/** The panel's width; stacked over a node panel, the shell widens the one below by its sliver. */
export const RECORD_PANEL_WIDTH = 460;

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Why the connection cannot be used, above its fields.
	problem: {
		marginBottom: 14,
	} as CSSProperties,

	// Adding: what the new connection will serve, at the owner chosen.
	forNode: {
		...commonStyles.textMuted,
		marginBottom: 14,
		padding: '8px 10px',
		background: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: 5,
		lineHeight: 1.5,
	} as CSSProperties,

	// The test verb and its outcome on one line.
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

	// The uses that resolve to it, one per line.
	usedBy: {
		...commonStyles.textMuted,
		lineHeight: 1.7,
	} as CSSProperties,

	// Whether it is its owner's default, with the verb that makes it so.
	defaultRow: {
		...commonStyles.textMuted,
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		marginBottom: 14,
	} as CSSProperties,

	// A small heading over a block of the body.
	blockLabel: {
		...commonStyles.labelUppercase,
		marginBottom: 6,
	} as CSSProperties,

	// Space above a banner in the body.
	bannerGap: {
		marginTop: 12,
	} as CSSProperties,

	// The destructive verb sits at the footer's left edge.
	footerLeft: {
		marginRight: 'auto',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** What the panel may do to the keyring (the page binds these to its store). */
export interface IConnectionActions {
	/** Adds a connection. */
	create(input: ICreateConnectionInput): Promise<IConnection>;
	/** Changes one. */
	update(connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection>;
	/** Deletes one. */
	remove(connectionId: string): Promise<void>;
	/** Tests a saved one, or one not added yet. */
	test(target: ConnectionTestTarget): Promise<IConnectionTestResult>;
	/** Loads one again as the server now holds it; undefined when it is gone. */
	refresh(connectionId: string): Promise<IConnection | undefined>;
	/**
	 * One connection with which secret fields it holds (`secretFieldsHeld`), read without a reload.
	 * Optional: without it, or when the server cannot say, the form offers no Remove.
	 */
	held?(connectionId: string): Promise<IConnection | undefined>;
}

/** Props for {@link ConnectionPanel}. */
export interface IConnectionPanelProps {
	/** The connection's type (its fields generate the form); absent when `services` lets the person pick it. */
	type?: IConnectionType;
	/** Adding from the Connections landing: the services to pick from, in a Service field first; the picked one's fields follow. */
	services?: IConnectionType[];
	/** The level a new connection is added to (the owner switch's first choice), or the edited one's level. */
	level: LevelRef;
	/** Adding: the levels the person may add for; more than one draws the owner switch (Me | My team | My workspace). */
	levels?: LevelRef[];
	/** The connection being edited; absent to add one. */
	connection?: IConnection;
	/** The caller (level names). */
	ctx: IAgentConnectionsContext;
	/** Adding: what a connection added at a level will serve, in a sentence. */
	note?: (level: LevelRef) => string;
	/** Adding: a name the keyring accepts for a connection at a level; the field starts on it and follows the owner until the person types their own. */
	suggestName?: (level: LevelRef) => string;
	/** Editing: the caller's uses that resolve to it, as the page names them; absent draws no list. */
	usedByNames?: string[];
	/** Editing: makes it its owner's default for its type; absent offers no such verb. */
	onSetDefault?: () => Promise<void>;
	/** The keyring operations. */
	actions: IConnectionActions;
	/** A new connection was added. */
	onCreated?: (connection: IConnection) => void;
	/** The connection was deleted. */
	onDeleted?: () => void;
	/** Closes the panel. */
	onClose: () => void;
}

/** Which confirmation is up. */
type Confirm = 'discard' | 'delete' | null;

/**
 * The Service field's options: every service, by label.
 *
 * @param services - The services.
 * @returns `[type, label]` pairs.
 */
function serviceOptions(services: readonly IConnectionType[]): Array<[unknown, string]> {
	return [...services].sort((a, b) => a.label.localeCompare(b.label)).map((service): [unknown, string] => [service.type, service.label]);
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the connection record panel.
 *
 * @param props - {@link IConnectionPanelProps}.
 * @returns The panel.
 */
export function ConnectionPanel({ type: givenType, services, level: givenLevel, levels, connection, ctx, note, suggestName, usedByNames, onSetDefault, actions, onCreated, onDeleted, onClose }: IConnectionPanelProps): ReactElement {
	const formRef = useRef<INodeConfigFormHandle | null>(null);
	const editing = connection !== undefined;
	// Whose a new connection will be: the owner switch moves it
	const [level, setLevel] = useState<LevelRef>(givenLevel);
	// The service: the one given, or the one picked in the Service field (none yet: no fields, nothing to add)
	const [picked, setPicked] = useState('');
	const type = givenType ?? services?.find((candidate) => candidate.type === picked);
	const fields = type?.fields ?? null;

	// The baseline the form opened with (moved by a Save that keeps the panel open)
	const [baseline, setBaseline] = useState(() => ({ name: connection?.name ?? suggestName?.(givenLevel) ?? '', config: configOfConnection(connection, fields), connection }));
	const [name, setName] = useState(baseline.name);
	const [nameTouched, setNameTouched] = useState(false);
	const [config, setConfig] = useState<IConfigTree>(baseline.config);
	// The secrets the form holds once the person cleared one (Remove, Disconnect); null until then. Such a
	// reset changes no config, so it is tracked here to count as an edit; the form restarts after a save
	const [draftHeld, setDraftHeld] = useState<readonly string[] | null>(null);
	// The held optional secrets the person removed in this draft, kept as asked whatever a read of what is held then
	// answers (a failed one included); cleared with the draft
	const [requested, setRequested] = useState<readonly string[]>([]);
	const resetDraft = (): void => {
		setDraftHeld(null);
		setRequested([]);
	};
	const [formEpoch, setFormEpoch] = useState(0);
	// The secret fields the server says it holds (`get`), read when an edit opens and after each save; undefined
	// until read, or when the server cannot say (then the type's declared secrets stand in, and nothing is removable)
	const [heldKnown, setHeldKnown] = useState<readonly string[] | undefined>(undefined);
	const [heldEpoch, setHeldEpoch] = useState(0);
	// The secret fields a save confirmed removed, until a read says what is held: the declared secrets that stand in
	// when the server cannot say never show one of them as held again
	const [clearedSaved, setClearedSaved] = useState<readonly string[]>([]);

	// What is happening, and what came back
	const [busy, setBusy] = useState<'saving' | 'testing' | 'deleting' | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [tested, setTested] = useState<ITestRun | null>(null);
	const [confirm, setConfirm] = useState<Confirm>(null);
	// The server's refusal of a move without the key: the field it named joins the sending fields until a save goes through
	const [refused, setRefused] = useState<IKeyAgainRefusal | null>(null);
	// After a refused destination and the reload: where the connection sends its key now, in words
	const [pointsTo, setPointsTo] = useState('');
	// What the last save's answer said its fields ask for that its node will not do (the save stood)
	const [warnings, setWarnings] = useState<readonly string[]>([]);
	// A connection just added with warnings: the panel stays to show them, its fields locked, until Done hands it back
	const [added, setAdded] = useState<IConnection | null>(null);
	const locked = busy !== null || added !== null;

	// A storage type's reach, an on/off control: off, the buckets it names; on, every one in the
	// account ("*"), which stands in the bucket list's place; the named ones are kept while it is on,
	// from the start the ones a saved connection names beside "*"
	const scopeWords = scopeWordsOf(fields);
	const scopeChoice = scopeChoiceOf(type, config);
	const namedScopes = useRef<unknown[]>(keptScopes([], baseline.config.scopes));

	// The fields render through the node-config form as a schema of their own
	const schema = useMemo((): INodeSchema => ({ properties: formFieldsFor(fields ?? [], scopeChoice) }), [fields, scopeChoice]);
	// What it holds as the form shows it: the server's answer once read, else the type's declared secrets
	const baseHeld = useMemo(
		() => heldKnown ?? (clearedSaved.length > 0 ? baseline.connection?.secretsSet?.filter((path) => !clearedSaved.includes(path)) : baseline.connection?.secretsSet),
		[heldKnown, clearedSaved, baseline.connection]
	);
	const dirty = connectionDraftDirty(name, config, baseline.name, baseline.config, draftHeld ?? undefined, baseHeld);
	// The last test's verdict, while the form is the one it ran against: an edit to the fields or a save retires it
	const verdict = shownVerdict(tested, config, baseline);
	// A saved connection is tested as saved: with unsaved edits, Test waits for the save
	const testable = testVerb(editing, dirty);
	const verbs = footerVerbs(editing, dirty);
	// The name's problem shows once something is typed or a Save was tried
	const nameProblem = nameTouched || name.length > 0 ? credentialNameProblem(name) : null;
	// A sign-in cannot finish here: a new connection holding one cannot be added yet
	const needsSignIn = !editing && fields !== null && signInRequired(fields, config);
	const current = baseline.connection;
	// Read which secret fields it holds: on opening an edit, and again after each save (heldEpoch)
	const heldOf = useRef(actions.held);
	heldOf.current = actions.held;
	const currentId = current?.id;
	useEffect(() => {
		const read = heldOf.current;
		if (!currentId || !read) return;
		let live = true;
		read(currentId).then(
			(answer) => {
				if (!live) return;
				setHeldKnown(answer?.secretFieldsHeld);
				// What is held is known again, so no confirmed removal needs holding back
				if (answer?.secretFieldsHeld) setClearedSaved([]);
			},
			() => {
				// Not known: the form shows the secrets as before and offers no Remove
				if (live) setHeldKnown(undefined);
			}
		);
		return () => {
			live = false;
		};
	}, [currentId, heldEpoch]);
	// The optional held secrets the person may remove, and those removed and not yet saved
	const removable = useMemo(() => removableSecretPaths(fields, config, heldKnown), [fields, config, heldKnown]);
	const removed = useMemo(() => (draftHeld !== null ? requested.filter((path) => !draftHeld.includes(path)) : []), [draftHeld, requested]);
	// The fields deciding where the key goes, as the server answers them, and any its refusal named
	const sending = useMemo(() => [...(type?.sendingFields ?? []), ...(refused?.paths ?? [])], [type, refused]);
	// What the save removes, as the save itself will send it (clearSecretFields): a removed field typed again is
	// replaced, not removed, so the banner leaves it out. A save the form would refuse removes what was removed
	const removedOnSave = useMemo(() => {
		if (!current || removed.length === 0) return removed;
		try {
			return buildConnectionUpdate(current, name, fields, config, sending, removed)?.clearSecretFields ?? [];
		} catch {
			return removed;
		}
	}, [current, name, fields, config, sending, removed]);
	// What the form shows as held: the draft once the person removed one, so a read of what is held that answers
	// meanwhile (after a save) cannot show a removed field as saved again; else what is held
	const heldForForm = draftHeld ?? baseHeld;
	/**
	 * The form's held list after the person cleared one (Remove, Disconnect):
	 * the draft, and the removable ones it no longer holds kept as removals,
	 * so a read of what is held that answers or fails meanwhile cannot drop one.
	 *
	 * @param next - The secrets the form holds now.
	 */
	const handleHeldChange = (next: readonly string[]): void => {
		const shown = heldForForm ?? [];
		setRequested((was) => [...new Set([...was.filter((path) => !next.includes(path)), ...shown.filter((path) => !next.includes(path) && removable.includes(path))])]);
		setDraftHeld(next);
	};
	const removedTitles = useMemo(() => {
		const titles = new Map(flattenLeaves(fields ?? []).map((entry) => [entry.path, typeof entry.property.title === 'string' ? entry.property.title : entry.path]));
		return removedOnSave.map((path) => titles.get(path) ?? path);
	}, [removedOnSave, fields]);
	// An edit moving where the key goes: each secret field says the key is needed again
	const notes = useMemo(() => (current ? keyAgainNotes(current, fields, config, sending, refused?.sentence) : {}), [current, fields, config, sending, refused]);

	/**
	 * Loads the connection again after the server refused where its key would
	 * go: the form shows it as the server holds it now (the typed key gone, so
	 * it is entered again only once the person has seen where it points), and
	 * says where that is.
	 *
	 * @param connectionId - The connection.
	 */
	const reloadAfterRefusal = async (connectionId: string): Promise<void> => {
		let fresh: IConnection | undefined;
		try {
			fresh = await actions.refresh(connectionId);
		} catch {
			fresh = undefined;
		}
		if (!fresh) {
			// A reload that failed (or found no record): where the connection points now is not known, so the
			// typed key goes, and is entered again once the person has checked the address. The refusal and its
			// sentence stay, as does every other edit
			setConfig((now) => withoutTypedSecrets(fields, now));
			return;
		}
		const freshConfig = configOfConnection(fresh, fields);
		// The named buckets kept aside start again from what the server holds, as when the form opened
		namedScopes.current = keptScopes([], freshConfig.scopes);
		setBaseline({ name: fresh.name, config: freshConfig, connection: fresh });
		// The form restarts with the reload, so it cannot show a held secret as removed while the draft reads clean
		if (draftHeld !== null) setFormEpoch((epoch) => epoch + 1);
		resetDraft();
		setName(fresh.name);
		setConfig(freshConfig);
		setRefused(null);
		setPointsTo(pointsToWords(fresh, fields, type?.sendingFields ?? []));
	};

	/**
	 * An edit made in the form: one that puts every bucket ("*") among the
	 * buckets enters every-bucket mode, so the named ones it held, saved or
	 * not, are kept aside first, as the toggle keeps them.
	 *
	 * @param next - The config the form now holds.
	 */
	const handleFormChange = (next: IConfigTree): void => {
		if (scopeChoice === 'named' && scopeChoiceOf(type, next) === 'every') namedScopes.current = keptScopes(namedScopes.current, config.scopes);
		setConfig(next);
	};

	/**
	 * Commits the validated values: adds (then returns to the opener) or saves
	 * (the panel stays open, clean).
	 *
	 * @param submitted - The fields' config, validated by the form.
	 */
	const persist = async (submitted: IConfigTree): Promise<void> => {
		// The name by the keyring's rule; no new sign-in connection; nothing twice, and nothing once the
		// connection is added and shown with its warnings (its fields are locked, and Done hands it on)
		if (credentialNameProblem(name) !== null || busy || needsSignIn || added) return;
		// Every bucket is "*", whatever the form (which no longer draws the list) hands back
		const values = scopeChoice === 'every' ? withScopeChoice(submitted, 'every', []) : submitted;
		setBusy('saving');
		setError(null);
		setWarnings([]);
		try {
			if (!current) {
				// Step 1 (add): create, then hand it back; the opener closes this panel. One added with
				// warnings stays open to show them first, and Done hands it back
				if (!fields || !type) return;
				const created = await actions.create(buildConnectionCreate(type.type, level, name, fields, values));
				if (created.warnings?.length) {
					setAdded(created);
					setWarnings(created.warnings);
					return;
				}
				onCreated?.(created);
				return;
			}
			// Step 1 (edit): only what changed, the key with a move of where it goes; nothing changed is already saved
			const changes = buildConnectionUpdate(current, name, fields, values, sending, removed);
			const saved = changes ? await actions.update(current.id, changes) : current;
			// What this save's answer says (none when nothing was sent)
			setWarnings(changes ? (saved.warnings ?? []) : []);
			// Step 2: the saved state is the new baseline, so the form is clean and stays open
			const savedConfig = configOfConnection(saved, fields);
			// The named ones kept aside follow the save: while every bucket is on, any the server added meanwhile join them
			namedScopes.current = keptScopes(scopeChoice === 'every' ? namedScopes.current : [], savedConfig.scopes);
			setBaseline({ name: saved.name, config: savedConfig, connection: saved });
			// A removed optional secret was sent as removed (clearSecretFields); any other removal sends nothing. The
			// server has removed it, so it leaves what is held now, and a read again that fails cannot bring it back;
			// one typed again in a later save is held again
			const confirmed = changes?.clearSecretFields ?? [];
			const retyped = Object.keys(changes?.secretFields ?? {});
			// A field sent this save is held now, as one removed is not: both reach what is held at once, so the form
			// does not wait on the read again to show them
			if (confirmed.length > 0 || retyped.length > 0) setHeldKnown((known) => (known ? [...new Set([...known.filter((path) => !confirmed.includes(path)), ...retyped])] : known));
			if (confirmed.length > 0 || retyped.length > 0) setClearedSaved((was) => [...new Set([...was.filter((path) => !retyped.includes(path)), ...confirmed])]);
			// The form opens again on what the connection holds, read again from the server; a field typed and saved
			// shows as saved again, its typing state gone with the form
			if (draftHeld !== null || retyped.length > 0) setFormEpoch((epoch) => epoch + 1);
			setHeldEpoch((epoch) => epoch + 1);
			resetDraft();
			setName(saved.name);
			setConfig(savedConfig);
			setRefused(null);
			setPointsTo('');
		} catch (caught) {
			// A refused destination (moved since the form loaded): load it again, say where it points, and the key is entered again
			const elsewhere = current ? destinationRefusal(caught) : null;
			if (elsewhere !== null && current) {
				await reloadAfterRefusal(current.id);
				setError(elsewhere);
				return;
			}
			// The edit stays in the form; a refusal of a move without the key asks for it at the secret fields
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
		// A type whose fields are unknown can change only its name
		if (!fields) {
			void persist(config);
			return;
		}
		formRef.current?.submit();
	};

	/** Test: a saved connection by id while the form is unchanged, a new one by what is typed. */
	const handleTest = async (): Promise<void> => {
		// One test at a time, none over unsaved edits or before a service is picked; its earlier result cleared while it runs, and the result keeps the form it ran against
		if (busy || !testable.enabled || !type) return;
		setBusy('testing');
		setTested(null);
		const against = { config, baseline };
		try {
			// The saved connection: the one open for editing, or the one just added and shown with its warnings
			const saved = current ?? added;
			const target: ConnectionTestTarget = saved ? { connectionId: saved.id } : { input: buildConnectionCreate(type.type, level, name, fields ?? [], config) };
			setTested({ result: await actions.test(target), ...against });
		} catch (caught) {
			// A test that could not run reads as a failed one, in the same words
			setTested({ result: { ok: false, message: errorMessage(caught) }, ...against });
		} finally {
			setBusy(null);
		}
	};

	/** Delete, after its confirmation: the opener closes the panel. */
	const handleDelete = async (): Promise<void> => {
		// The confirmation closes; the panel stays busy until the opener closes it, or shows why it could not
		if (!current) return;
		setConfirm(null);
		setBusy('deleting');
		setError(null);
		try {
			await actions.remove(current.id);
			onDeleted?.();
		} catch (caught) {
			setError(errorMessage(caught));
			setBusy(null);
		}
	};

	/**
	 * A service picked in the Service field: its fields replace the last one's, empty.
	 *
	 * @param value - The type picked.
	 */
	const handlePick = (value: string): void => {
		setPicked(value);
		setConfig({});
		setTested(null);
	};

	/**
	 * The reach turned on or off: on (every bucket) keeps the named ones
	 * aside, and off brings those back.
	 *
	 * @param every - On: every bucket in the account.
	 */
	const handleEveryScope = (every: boolean): void => {
		const choice: ScopeChoice = every ? 'every' : 'named';
		if (choice === scopeChoice) return;
		if (choice === 'every') {
			const scopes = config.scopes;
			namedScopes.current = Array.isArray(scopes) ? scopes : [];
		}
		setConfig(withScopeChoice(config, choice, namedScopes.current));
	};

	/**
	 * The owner switch: whose the new connection will be. A name still on its
	 * suggestion follows to the new owner's; one the person typed stays.
	 *
	 * @param key - The level's key.
	 */
	const handleOwner = (key: string): void => {
		const next = levels?.find((candidate) => levelKey(candidate) === key);
		if (!next) return;
		const suggested = suggestName?.(next);
		if (suggested !== undefined && name === baseline.name) {
			setName(suggested);
			setBaseline((was) => ({ ...was, name: suggested }));
		}
		setLevel(next);
	};

	/** Make it the default: its owner's uses of the type resolve to it. */
	const handleSetDefault = async (): Promise<void> => {
		if (busy || !onSetDefault) return;
		setBusy('saving');
		setError(null);
		try {
			await onSetDefault();
		} catch (caught) {
			setError(errorMessage(caught));
		} finally {
			setBusy(null);
		}
	};

	/** Cancel: a dirty form asks first; silent discard is banned. */
	const handleCancel = (): void => {
		if (busy) return;
		if (dirty) setConfirm('discard');
		else onClose();
	};

	/** Closes a panel whose connection was just added with warnings: the opener takes it, as an add without them does. */
	const handleDone = (): void => {
		if (added && onCreated) onCreated(added);
		else onClose();
	};

	// --- Footer: [Delete] left · [Save]/[Add connection] on change · [Cancel]; [Done] alone once added with warnings ---
	const footer = added ? (
		<Button variant="primary" small onClick={handleDone}>
			Done
		</Button>
	) : (
		<>
			{verbs.del && (
				<span style={styles.footerLeft}>
					<Button variant="danger" small disabled={busy !== null} onClick={() => setConfirm('delete')}>
						Delete
					</Button>
				</span>
			)}
			{verbs.primary && (
				<Button variant="primary" small disabled={busy !== null || needsSignIn || (!editing && !fields)} onClick={handleSave}>
					{busy === 'saving' ? 'Saving…' : editing ? verbs.primary : addVerb(level)}
				</Button>
			)}
			<Button variant="ghost" small disabled={busy !== null} onClick={handleCancel}>
				Cancel
			</Button>
		</>
	);

	return (
		<>
			<DetailPanel
				open
				contained
				onClose={added ? handleDone : onClose}
				avatar={<TypeTile label={type?.label ?? NEW_CONNECTION_LABEL} size={28} />}
				title={type ? connectionPanelTitle(type.label, current) : 'New connection'}
				subtitle={type ? `${type.label} · for ${levelHeading(level, ctx)}` : `for ${levelHeading(level, ctx)}`}
				width={RECORD_PANEL_WIDTH}
				dirty={dirty && !added}
				busy={busy !== null}
				footer={footer}
			>
				{/* Adding: what the new connection will serve, at the owner chosen */}
				{note && !editing && <div style={styles.forNode}>{note(level)}</div>}

				{/* Adding, for an admin: whose it will be */}
				{!editing && levels && levels.length > 1 && (
					<PropertyField id={OWNER_ID} title="This connection is for">
						<ToggleGroup options={levels.map((candidate) => ({ id: levelKey(candidate), label: addLevelLabel(candidate) }))} value={levelKey(level)} onChange={handleOwner} disabled={locked} aria-label="This connection is for" />
					</PropertyField>
				)}

				{/* One that cannot be used: why, in the server's words, above its fields; Delete stays in the footer */}
				{current?.problem && (
					<div style={styles.problem}>
						<Banner variant="warning">{current.problem}</Banner>
					</div>
				)}

				{/* Reloaded after a refused destination: where the key goes now, before it is entered again */}
				{pointsTo && (
					<div style={styles.problem}>
						<Banner variant="warning">{pointsTo}</Banner>
					</div>
				)}

				{/* Adding from the landing: the service first; its fields follow once picked */}
				{services && (
					<PropertyField id={SERVICE_ID} title="Service" required>
						<EnumWidget id={SERVICE_ID} options={serviceOptions(services)} value={picked || undefined} required disabled={locked} onChange={(value) => handlePick(String(value))} />
					</PropertyField>
				)}

				<PropertyField id={NAME_ID} title="Name" description={CREDENTIAL_NAME_HINT} required error={nameProblem}>
					<InputField id={NAME_ID} value={name} placeholder={credentialNamePlaceholder(type?.type ?? 'connection')} disabled={locked} aria-invalid={nameProblem ? true : undefined} aria-describedby={nameProblem ? `${NAME_ID}-error ${NAME_ID}-help` : `${NAME_ID}-help`} data-rr-autofocus={(!editing && !services) || undefined} onChange={(event) => setName(event.target.value)} />
				</PropertyField>

				{/* Held optional secrets the person removed: removed when the form is saved, until then undone in one step */}
				{removedOnSave.length > 0 && (
					<div style={styles.problem}>
						<Banner variant="info">
							{`Removed when you save: ${removedTitles.join(', ')}. `}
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
						</Banner>
					</div>
				)}

				{/* The type's own fields, generated from its property definitions (a picked service's anew) */}
				{type &&
					(fields ? (
						<OAuthEnvProvider value={NO_OAUTH}>
							<NodeConfigForm key={`${type.type}-${formEpoch}`} ref={formRef} schema={schema} config={config} onChange={handleFormChange} onSubmit={(values) => void persist(values)} nodeId={`connection-${type.type}`} disabled={locked} notes={notes} heldSecrets={heldForForm} onHeldSecretsChange={handleHeldChange} removableSecrets={removable} />
							{/* A storage type's reach, under its bucket list (its last field): off, the named buckets; on, every one in the account */}
							{scopeChoice && scopeWords && (
								<PropertyField id={EVERY_SCOPE_ID} title={everyScopeLabel(scopeWords)} description={everyScopeHelp(scopeWords)}>
									<BooleanWidget id={EVERY_SCOPE_ID} value={scopeChoice === 'every'} onChange={handleEveryScope} disabled={locked} describedBy={`${EVERY_SCOPE_ID}-help`} />
								</PropertyField>
							)}
						</OAuthEnvProvider>
					) : (
						<Banner variant="warning">The fields of a {type.label} connection are not available here yet.</Banner>
					))}

				{needsSignIn && (
					<div style={styles.bannerGap}>
						<Banner variant="warning">A {type?.label} sign-in cannot be completed here yet, so this kind of connection cannot be added here.</Banner>
					</div>
				)}

				{/* Test is a verb, not a field: it runs at once and changes nothing */}
				{type && (
					<div style={styles.testRow}>
						<Button variant="secondary" small disabled={busy !== null || !testable.enabled} onClick={() => void handleTest()}>
							{busy === 'testing' ? 'Testing…' : 'Test connection'}
						</Button>
						{testable.hint && <span style={styles.testHint}>{testable.hint}</span>}
						{verdict && <ConnectionTestView typeLabel={type.label} result={verdict} />}
					</div>
				)}

				{/* Editing: whether it is its owner's default for its type, and the verb that makes it so */}
				{connection && type && connection.isDefault !== undefined && (
					<div style={styles.defaultRow}>
						{connection.isDefault ? (
							<span>{connection.level.kind === 'user' ? `Your default for ${type.label}: everything of yours uses it unless you choose otherwise.` : `The default for ${type.label}: everyone in ${levelHeading(connection.level, ctx)} uses it unless they use their own${connection.level.kind === 'org' ? " or their home team's default" : ''}.`}</span>
						) : (
							<>
								<span>{`Not the default for ${type.label}.`}</span>
								{onSetDefault && connection.canEdit && (
									<Button variant="secondary" small disabled={busy !== null} onClick={() => void handleSetDefault()}>
										Make it the default
									</Button>
								)}
							</>
						)}
					</div>
				)}

				{/* Editing: the caller's uses that resolve to it (never anyone else's) */}
				{usedByNames && (
					<div>
						<div style={styles.blockLabel}>Your uses</div>
						<div style={styles.usedBy}>{usedByNames.length > 0 ? usedByNames.map((line) => <div key={line}>{line}</div>) : 'None of your listed uses resolve to it.'}</div>
					</div>
				)}

				{error && (
					<div style={styles.bannerGap}>
						<Banner variant="error">{error}</Banner>
					</div>
				)}

				{/* Saved, with what its fields ask for that its node will not do, in the server's words */}
				{warnings.length > 0 && (
					<div style={styles.bannerGap}>
						<Banner variant="warning">{savedWithWarnings(added !== null, warnings)}</Banner>
					</div>
				)}
			</DetailPanel>

			{/* The stock confirmations, above every panel */}
			{confirm === 'discard' && <ConfirmDialog title="Discard changes?" message="Your unsaved changes will be lost." confirmLabel="Discard" cancelLabel="Keep Editing" destructive onConfirm={onClose} onCancel={() => setConfirm(null)} />}
			{confirm === 'delete' && current && <ConfirmDialog title="Delete connection?" message={deleteConfirmMessage(current)} confirmLabel="Delete" destructive onConfirm={() => void handleDelete()} onCancel={() => setConfirm(null)} />}
		</>
	);
}
