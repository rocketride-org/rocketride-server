// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * NodeConfigForm — the form handler for a node's configuration, one recursive
 * `render(properties, config)` over three primitives (plan §5.6.5):
 *
 *   display = get(config, path) ?? default   (a ghost while nothing is stored)
 *   change  = set(config, path, value)        (ONE key; a branch switch is a set)
 *   reset   = delete(config, path)            (the ghost default returns)
 *
 * For a selector it picks `enum[stored ?? default]` and recurses into that
 * branch's properties with the SAME config, so nesting is recursion and
 * `path` already encodes depth. No defaults are materialized, no clearing
 * logic, no shape reconciliation, no per-node knowledge.
 *
 * Form-owned edge cases: a stored selector value with no branch (renamed in a
 * later node version) is an ERROR STATE showing the stale value with reset,
 * never a silent fallback; inline validation comes from the leaf descriptor
 * through the same rules the server runs (validate.ts). `name` stays
 * editor-owned (the container renders it). Flags drive affordances only:
 * `secret` masks, `readonly` disables, `hidden` skips,
 * and a property present in `params` shows the expose chip (plan §5.5).
 *
 * The form is context-free: everything arrives through props and the
 * CONTAINER owns the config, dirty tracking, what Save does, and — for the
 * expose chip — the pipeline's `parameters` map. An `oauth2` field (a sign-in
 * connection's grant) shows only whether a grant is held, with Disconnect:
 * signing in is the connection screen's, never this form's.
 *
 * A schema with a `credentials` block keeps the connection's own fields out
 * of the node's properties and out of validation: they belong to the
 * connection, typed on the connection screen and kept in the keyring. A
 * value still stored under one of them, from before the field moved, stays
 * an unknown key but does not fail a submit: there is no field here to fix it.
 * The node names its connection at the root of its config (`connection`).
 * That key is no schema property: this form draws no field for it, never
 * reports it, and keeps it through every edit; the node panel draws the
 * connection field above the form.
 *
 * `"deprecated": true` on a field, a group, a choice of a list or a branch of
 * a selector is read here and in the model for every kind of field: a
 * deprecated field or group is drawn only while the config holds a value for
 * it, a control lists a deprecated choice only while it is in use, each with
 * "(deprecated)" after its title, and a deprecated choice is never the
 * default (model.ts, `choicesFor` and `defaultOf`).
 *
 * `"advanced": true` on a field, a group or a selector marks a setting few
 * people change. Its field is drawn under one closed "More options" line
 * below the others, a selector with its chosen branch and a group with its
 * children. The line starts open when a setting under it holds a value
 * other than its declared default or shows a problem, and a refused submit
 * opens it again, so nothing a person set or must fix stays out of sight.
 * A flagged field that must be given (required with no default, or left to
 * choose by the connection) stays above the line. The flag changes where a
 * field is drawn and nothing else: its value, its default and its
 * validation are those of any other field.
 *
 * What the node's connection allows (`allowed`, by the path of each setting
 * it narrows) goes through the same rule: a choice is offered when it is
 * allowed and not deprecated (`isOffered`), and the default is the declared
 * one when it is offered. A number is held to the allowed range; text the
 * connection lists exactly is a dropdown of those values, and text it lists
 * with a pattern stays a text box whose value is checked as typed. A setting
 * the connection allows exactly one value for is drawn fixed at that value,
 * "Set by <connection>"; a submit writes that value into the config and the
 * form checks the config with it, so a selector's branch is the one drawn.
 * Once stored it is the node's own value. A setting with nothing stored whose declared default
 * the connection does not allow (or that declares none) shows no default: it
 * asks "Choose a <setting>". A submit is refused until the person chooses
 * only when the connection allows nothing there, as the server refuses the
 * run; otherwise it is only asked, as a start judges no value the node does
 * not store and the node checks the value it uses. A stored value that is not allowed is
 * kept and marked "not allowed by <connection>". The comparison is the one
 * every side makes (scopes.ts, `allows`).
 */

import { CSSProperties, ReactNode, forwardRef, useCallback, useImperativeHandle, useMemo, useRef, useState } from 'react';
import type { ServiceParamDescriptor, ServiceProperty } from 'rocketride';
import { Banner } from '../banner/Banner';
import { Button } from '../button/Button';
import { Disclosure } from '../disclosure/Disclosure';
import { commonStyles } from '../../themes/styles';

import { withoutCredentialFields } from './credentialFields';
import { IAllowedValues, IConfigTree, INodeSchema, MORE_OPTIONS, arrayItem, chooseSentence, chooseWords, choicesFor, clearSecure, defaultOf, deleteAtPath, dottedNames, effectiveValue, flattenLeaves, getAtPath, holdsValue, isDeprecated, isFlagged, isGroup, isReachable, isStoredSecurely, leafKind, markDeprecated, mustChoose, notAllowedBy, paramDescriptor, selectorBranches, setAtPath, setByConnection, usesOnlyValue, withoutRetiredKeys } from './model';
import { allows, allowsSome, exactValues, only, rangeOf } from './scopes';
import { IConfigProblem, isStaleCredentialValue, validateConfig } from './validate';
import ArrayWidget from './widgets/ArrayWidget';
import BooleanWidget from './widgets/BooleanWidget';
import EnumWidget from './widgets/EnumWidget';
import ExposeNameDialog from './widgets/ExposeNameDialog';
import OAuthWidget, { oauthProviderOf } from './widgets/OAuthWidget';
import PropertyField from './widgets/PropertyField';
import TextWidget from './widgets/TextWidget';
import UploadWidget from './widgets/UploadWidget';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	// A grouped subsection.
	group: {
		marginBottom: 14,
	} as CSSProperties,

	groupTitle: {
		...commonStyles.sectionHeaderLabel,
		marginBottom: 8,
	} as CSSProperties,

	groupBody: {
		paddingLeft: 10,
		borderLeft: '2px solid var(--rr-border)',
	} as CSSProperties,

	// A selector's branch properties, indented under the selector.
	branch: {
		paddingLeft: 10,
		borderLeft: '2px solid var(--rr-border)',
		marginBottom: 14,
	} as CSSProperties,

	// Stale-selector error state (the file holds a value with no branch).
	stale: {
		...commonStyles.textMuted,
		color: 'var(--rr-color-error)',
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		marginTop: 4,
	} as CSSProperties,

	// One line per problem the fields cannot carry, inside the banner above
	// them. A div because this is the text layout of a message, not a control:
	// the shell has the Banner that holds it and nothing smaller for a line
	// inside one. Existing tokens only; the colour is the Banner's own.
	orphanLine: {
		marginTop: 4,
	} as CSSProperties,
};

// =============================================================================
// Props
// =============================================================================

/** Imperative handle — the container's Save button drives the submit. */
export interface INodeConfigFormHandle {
	/**
	 * Validates; on success calls `onSubmit`, else `onError`. Returns whether it
	 * passed. A value left under a credential's field does not fail it (see
	 * `isStaleCredentialValue`); `onSubmit` gets the config with it kept.
	 */
	submit(): boolean;
}

/** The expose-chip contract the container (owner of the `parameters` map) provides. */
export interface INodeConfigExposure {
	/** The canvas node id — targets in the map are `nodeId.path`. */
	nodeId: string;
	/** The node's display title (dialog subtitle). */
	nodeTitle: string;
	/** The pipeline's current `parameters` map (public name → `nodeId.path`). */
	parameters: Record<string, string>;
	/** Exposes (or renames) a property under `name`. */
	onExpose: (path: string, name: string) => void;
	/** Removes a property's exposure. */
	onUnexpose: (path: string) => void;
	/** Renders a target for the collision message ("Depth Estimation · max_edge"). */
	describeTarget: (target: string) => string;
}

/** Props for {@link NodeConfigForm}. */
export interface INodeConfigFormProps {
	/** The service's resolved schema (`properties` with paths, `params`, a `credentials` block). */
	schema: INodeSchema;
	/** The node's stored config — the container owns it. */
	config: IConfigTree;
	/** Fired with the new config on every edit. */
	onChange: (config: IConfigTree) => void;
	/** Fired with the config when a submit passes validation. */
	onSubmit: (config: IConfigTree) => void;
	/** Fired with the problems on a failed submit. Optional. */
	onError?: (problems: IConfigProblem[]) => void;
	/** Disables every field (e.g. while the container saves). Optional. */
	disabled?: boolean;
	/** The node's logical type: the validator tolerates a root `type` that echoes it. Optional. */
	provider?: string;
	/** The canvas node id, in each field's element id. Optional. */
	nodeId?: string;
	/** Expose-chip support; absent → no chips (hosts without a parameters map). Optional. */
	exposure?: INodeConfigExposure;
	/**
	 * The container's own inline notes, by field path, shown at the field as
	 * its message when the field has none of its own (a connection whose key
	 * must be entered again). Optional.
	 */
	notes?: Readonly<Record<string, string>>;
	/**
	 * The field paths whose values are saved securely, held outside the config
	 * (an Agent Connection's sealed secrets). Such a secret field shows masked
	 * ("Saved securely", with Replace) and satisfies its requirement without a
	 * value; clearing one (Remove, Disconnect) drops it from the form's held
	 * list until the host hands a new list. Absent: nothing is held. Optional.
	 */
	heldSecrets?: readonly string[];
	/**
	 * Called with the form's new held list whenever the person clears a held
	 * secret (Remove, Disconnect). Clearing one changes the held list but not
	 * the config (the value was never in it), so a host that tracks unsaved
	 * edits learns of the reset here. Not called for a list the host hands in.
	 * Optional.
	 */
	onHeldSecretsChange?: (held: readonly string[]) => void;
	/**
	 * The held secret field paths the person may remove (an Agent Connection's
	 * optional secrets it is known to hold). Such a field shows Remove beside
	 * Replace; Remove drops it from the held list, as a cleared upload does,
	 * and the host sends the removal when it saves. Absent: no Remove.
	 * Optional.
	 */
	removableSecrets?: readonly string[];
	/**
	 * What the node's connection allows, by the path of each setting it
	 * narrows (the connection's entry for the setting, its name, and whether
	 * the value is one path segment). Each such field offers only what is
	 * allowed: a choice lists the allowed choices that are not deprecated; a
	 * number is held to the allowed range; text becomes a dropdown of the
	 * listed values, or stays a text box checked as typed when a listed value
	 * is a pattern; a field whose connection allows exactly one value is
	 * drawn fixed at it; one left to choose asks for a value (see the file's
	 * comment). A stored value that is not allowed
	 * stays, marked "not allowed by <connection>". Absent: nothing narrows
	 * the fields. Optional.
	 */
	allowed?: IAllowedValues;
	/**
	 * The field paths another form over the same config draws (the connection
	 * screen keeps its rarely used fields under "More options"). This form
	 * draws no field for them and lists none of their problems; their problems
	 * still block a submit and reach `onError`. Optional.
	 */
	drawnElsewhere?: ReadonlySet<string>;
}

/** The held list when the host passes none. */
const NO_HELD_SECRETS: readonly string[] = [];

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the node configuration form.
 *
 * @param props - {@link INodeConfigFormProps}.
 * @returns The form element.
 */
const NodeConfigForm = forwardRef<INodeConfigFormHandle, INodeConfigFormProps>(function NodeConfigForm({ schema, config: given, onChange, onSubmit, onError, disabled = false, provider, nodeId, exposure, notes, heldSecrets = NO_HELD_SECRETS, onHeldSecretsChange, removableSecrets = NO_HELD_SECRETS, allowed, drawnElsewhere }, ref) {
	// Required-empty messages stay quiet until the leaf was touched or a submit
	// was attempted; every other problem (type, enum, bounds, stale selector)
	// shows at once.
	const [touched, setTouched] = useState<Set<string>>(() => new Set());
	const [submitted, setSubmitted] = useState(false);
	const [exposingPath, setExposingPath] = useState<string | null>(null);
	// "More options" as the person left it; null until they click it, and again after a refused submit
	const [moreToggled, setMoreToggled] = useState<boolean | null>(null);
	// Whether a setting under "More options" has held a value other than its default, or shown a problem: once open for that, it stays open
	const moreNeeded = useRef(false);

	// The config the form edits: a root key an old pipe may still carry
	// (RETIRED_ROOT_KEYS) is left out, so no edit or submit hands it back
	const config = useMemo(() => withoutRetiredKeys(given), [given]);

	// What is held securely: the host's list, less any the person cleared
	// (Remove, Disconnect); a new list from the host starts over from it
	const [cleared, setCleared] = useState<{ of: readonly string[]; held: readonly string[] }>(() => ({ of: heldSecrets, held: heldSecrets }));
	const held = cleared.of === heldSecrets ? cleared.held : heldSecrets;
	const heldRef = useRef(held);
	heldRef.current = held;

	// The node's own schema: a connection's fields do not render here, and the
	// validator leaves them out by the same rule. A secret held securely
	// satisfies its requirement without a value in the config
	const ownSchema = useMemo(() => withoutCredentialFields(schema), [schema]);
	// Declared names holding a dot ("gpt-5.2") segment as one key
	const dotted = useMemo(() => dottedNames(ownSchema.properties), [ownSchema.properties]);
	// The settings whose connection allows exactly one value the node uses: a fixed field
	const onlyPaths = useMemo(() => new Set(Object.keys(allowed ?? {}).filter((path) => usesOnlyValue(getAtPath(config, path, dotted), allowed?.[path]))), [allowed, config, dotted]);
	// The config a submit saves: each reachable fixed setting with nothing stored holds the connection's one value,
	// so what the form draws, what it checks and what the server reads are the same
	const saving = useMemo(() => {
		const byPath = new Map(flattenLeaves(ownSchema.properties).map((entry) => [entry.path, entry]));
		let next = config;
		for (const path of onlyPaths) {
			const entry = byPath.get(path);
			const one = only(allowed?.[path]?.entry);
			const stored = getAtPath(config, path, dotted);
			if (!entry || one === null || (stored !== undefined && stored !== null && stored !== '') || !isReachable(config, entry, byPath, dotted)) continue;
			next = setAtPath(next, path, leafKind(entry.property) === 'array' ? [one] : one, dotted);
		}
		return next;
	}, [allowed, config, dotted, onlyPaths, ownSchema.properties]);
	// `provider` rides the check so the resolver's tolerated root `type` echo is not a problem
	// this form refuses the save for (validate.ts, step 1)
	const problems = useMemo(() => validateConfig(schema, saving, provider).filter((problem) => !isStoredSecurely(held, problem.path)), [schema, saving, held, provider]);
	const problemAt = useMemo(() => new Map(problems.map((problem) => [problem.path, problem.message])), [problems]);
	// The reachable settings the person must choose a value for (mustChoose), each with the sentence its field shows
	const unchosen = useMemo(() => {
		const leaves = flattenLeaves(ownSchema.properties);
		const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
		const found = new Map<string, string>();
		for (const [path, allowance] of Object.entries(allowed ?? {})) {
			const entry = byPath.get(path);
			if (!entry || !mustChoose(getAtPath(config, path, dotted), entry.property, allowance) || !isReachable(config, entry, byPath, dotted)) continue;
			found.set(path, chooseSentence(String(entry.property.title ?? entry.property.name ?? path), allowance.connection));
		}
		return found;
	}, [allowed, config, dotted, ownSchema.properties]);
	// The settings left to choose that a start refuses: one the connection allows nothing for. A start
	// judges no value the node does not store; the node checks the value it uses on each use
	const refusing = useMemo(() => new Set([...unchosen.keys()].filter((path) => !allowsSome(allowed?.[path]?.entry))), [allowed, unchosen]);
	// What keeps a submit from passing: every problem but a value left under a
	// credential's field, which has no field here to fix it in; and every setting left to choose that a start refuses
	const blocking = useMemo(() => [...problems.filter((problem) => !isStaleCredentialValue(schema, problem) && !refusing.has(problem.path)), ...[...unchosen].filter(([path]) => refusing.has(path)).map(([path, message]): IConfigProblem => ({ path, message }))], [schema, problems, unchosen, refusing]);
	// Every path the schema declares a leaf at, whether or not a field renders
	// for it. It decides which sentence a problem with no field gets: a path
	// the schema does not declare is a key the node has no setting for, and one
	// it does declare is a setting this form does not show.
	const declaredPaths = useMemo(() => new Set(flattenLeaves(ownSchema.properties).map((entry) => entry.path)), [ownSchema.properties]);

	// Edits apply to the LATEST config, not the one a callback closed over: an
	// upload finishing after another field changed must not undo that change.
	const configRef = useRef(config);
	configRef.current = config;

	useImperativeHandle(
		ref,
		() => ({
			submit: () => {
				setSubmitted(true);
				if (blocking.length > 0) {
					// A problem under a closed "More options" opens it
					setMoreToggled(null);
					onError?.(blocking);
					return false;
				}
				onSubmit(saving);
				return true;
			},
		}),
		[blocking, saving, onSubmit, onError]
	);

	// --- The three primitives ----------------------------------------------
	const set = useCallback(
		(path: string, value: unknown) => {
			setTouched((prev) => new Set(prev).add(path));
			const next = value === undefined ? deleteAtPath(configRef.current, path, dotted) : setAtPath(configRef.current, path, value, dotted);
			configRef.current = next;
			onChange(next);
		},
		[onChange, dotted]
	);
	// Reset is credential-aware: a value held securely leaves the held list
	// too, so the field reads as empty and takes a new value.
	const reset = useCallback(
		(path: string) => {
			setTouched((prev) => new Set(prev).add(path));
			const next = clearSecure(configRef.current, heldRef.current, path, dotted);
			configRef.current = next.config;
			if (next.held !== heldRef.current) {
				heldRef.current = next.held;
				setCleared({ of: heldSecrets, held: next.held });
				onHeldSecretsChange?.(next.held);
			}
			onChange(next.config);
		},
		[onChange, onHeldSecretsChange, dotted, heldSecrets]
	);

	/** The inline message for a leaf, honouring the touched / submitted rule; else the container's note for it. */
	const messageFor = (path: string): string | null => {
		const message = problemAt.get(path);
		if (!message || (message === 'is required' && !touched.has(path) && !submitted)) return notes?.[path] ?? null;
		return message;
	};

	/** The expose-chip state of a leaf, when it is a `param` and the host owns a map. */
	const exposeFor = (path: string): { publicName?: string; onClick: () => void } | undefined => {
		if (!exposure || !paramDescriptor(ownSchema, path)) return undefined;
		const target = `${exposure.nodeId}.${path}`;
		const publicName = Object.entries(exposure.parameters).find(([, candidate]) => candidate === target)?.[0];
		return { publicName, onClick: () => setExposingPath(path) };
	};

	const elementId = (path: string): string => `rr-cfg-${nodeId ?? 'node'}-${path.replace(/[^A-Za-z0-9_-]/g, '-')}`;

	// =====================================================================
	// render(properties, config) — the recursion
	// =====================================================================

	// The paths that got a field THIS render, filled by render() below and read
	// once after it. A plain local, rebuilt every render on purpose: a ref or a
	// module variable would carry last render's paths into this one, so a
	// double render or a re-render after an edit would judge the banner against
	// a stale set — and the failure would be a message that lingers after its
	// problem is fixed, or none when there is one.
	//
	// Collected rather than re-derived because render() skips on five separate
	// rules (`hidden`, a deprecated field or group holding nothing, a constant
	// or unrenderable kind, an empty group, and an unreachable selector
	// branch), and a second copy of those rules in this
	// file would be right today and wrong the first time one of them changes.
	const rendered = new Set<string>();

	// The fields drawn under "More options" THIS render (`"advanced": true`),
	// and whether one of them holds a value other than its declared default
	// (a connection stores each field at its default) or shows a problem. Plain locals
	// filled by render(), for the reason `rendered` is one.
	const more: ReactNode[] = [];
	let moreHolds = false;
	let moreProblem = false;

	const render = (properties: ServiceProperty[] | undefined, keyPrefix: string, inMore = false): ReactNode[] => {
		const out: ReactNode[] = [];
		for (const [index, property] of (properties ?? []).entries()) {
			if (!property || typeof property !== 'object') continue;
			if (isFlagged(property, 'hidden')) continue;
			// A deprecated field or group is drawn only while the config holds a value under it
			const deprecated = isDeprecated(property);
			if (deprecated && !holdsValue(config, property, dotted)) continue;
			const key = `${keyPrefix}/${typeof property.path === 'string' ? property.path : (property.name ?? index)}`;
			// A setting few people change, not already under one that is
			const advanced = !inMore && isFlagged(property, 'advanced');

			// A grouped subsection: no value of its own, children carry the paths
			if (isGroup(property)) {
				const children = render(property.properties as ServiceProperty[], key, inMore || advanced);
				if (children.length === 0) continue;
				(advanced ? more : out).push(
					<div key={key} style={styles.group}>
						{property.title ? <div style={styles.groupTitle}>{markDeprecated(String(property.title), deprecated)}</div> : null}
						<div style={styles.groupBody}>{children}</div>
					</div>
				);
				continue;
			}

			const path = typeof property.path === 'string' ? property.path : '';
			if (!path) continue;
			// Another form over the same config draws it
			if (drawnElsewhere?.has(path)) continue;
			const kind = leafKind(property);
			if (kind === 'constant' || kind === 'other') continue;

			// What the node's connection allows here, and the value under it; none
			// while the person must choose one
			const allowance = allowed?.[path];
			const stored = getAtPath(config, path, dotted);
			const choose = unchosen.get(path) ?? null;
			// Under "More options", unless it must be given: required with no default, or left to choose
			const down = advanced && choose === null && !(isFlagged(property, 'required') && (property.default === undefined || property.default === null));
			const under = inMore || down;
			const sink = down ? more : out;
			if (under && stored !== undefined && stored !== null && JSON.stringify(stored) !== JSON.stringify(property.default)) moreHolds = true;
			const value = choose ? undefined : effectiveValue(config, property, dotted, allowance);
			const title = String(property.title ?? property.name ?? path);

			// Past every skip: this leaf gets a field, so its own problem has
			// somewhere to appear and the banner must not repeat it.
			rendered.add(path);

			// Exactly one allowed value: the node uses it, shown fixed by the
			// connection; a selector's chosen branch still draws its own fields
			if (onlyPaths.has(path) && allowance) {
				const one = only(allowance.entry);
				const id = elementId(path);
				const label = choicesFor(property, [one], allowance).find(([choice]) => choice === one)?.[1] ?? String(one);
				sink.push(
					<PropertyField key={key} id={id} title={markDeprecated(title, deprecated)} description={setByConnection(title, allowance.connection)} error={null}>
						<EnumWidget id={id} options={[[one, label]]} value={one} onChange={() => undefined} disabled describedBy={`${id}-help`} />
					</PropertyField>
				);
				const chosen = kind === 'selector' ? selectorBranches(property).find(([branchValue]) => branchValue === one) : undefined;
				const children = chosen ? render(chosen[1]?.properties, `${key}=${chosen[0]}`, under) : [];
				if (children.length > 0) sink.push(<div key={`${key}@branch`} style={styles.branch}>{children}</div>);
				continue;
			}

			const ghost = stored === undefined || stored === null;
			const fallback = choose ? undefined : allowance ? defaultOf(property, allowance) : property.default;
			const hasDefault = fallback !== undefined && fallback !== null;
			const readonly = disabled || isFlagged(property, 'readonly');
			const required = isFlagged(property, 'required') || (choose !== null && refusing.has(path));
			const description = typeof property.description === 'string' ? property.description : '';
			// A setting the connection narrows: choices mark what it does not allow
			// in their list; text it lists exactly is a dropdown; any other value it
			// does not allow says so at the field
			const choiceKind = kind === 'selector' || kind === 'enum' || (kind === 'array' && Array.isArray(arrayItem(property)?.enum));
			const listed = allowance && !choiceKind && (kind === 'string' || kind === 'array') ? exactValues(allowance.entry) : null;
			const present = value !== undefined && value !== null && value !== '' && !(Array.isArray(value) && value.length === 0);
			const refused = allowance && !choiceKind && !listed && present && !allows(allowance.entry, value, allowance) ? notAllowedBy(allowance.connection) : null;
			const message = choose ?? messageFor(path) ?? refused;
			if (under && message) moreProblem = true;
			const id = elementId(path);
			// Reset is an edit: it goes with the control when the field is read-only
			const frame = { id, title: markDeprecated(title, deprecated), description, required, ghost: ghost && hasDefault, onReset: !readonly && !ghost && (hasDefault || !required) ? () => reset(path) : undefined, error: message, expose: exposeFor(path) };
			// The message and help the frame renders, announced with the control
			const describedBy = (shownError: string | null): string | undefined => [shownError ? `${id}-error` : '', description ? `${id}-help` : ''].filter(Boolean).join(' ') || undefined;

			// A selector: its own value, then the chosen branch with the SAME config
			if (kind === 'selector') {
				const branches = selectorBranches(property);
				const branch = branches.find(([branchValue]) => branchValue === value);
				const stale = value !== undefined && value !== null && !branch;
				if (under && stale) moreProblem = true;
				sink.push(
					<PropertyField key={key} {...frame} error={stale ? null : message}>
						<EnumWidget id={id} options={choicesFor(property, [value], allowance)} value={value} ghost={ghost && hasDefault} onChange={(next) => set(path, next)} disabled={readonly} required={required} invalid={Boolean(message) || stale} describedBy={describedBy(stale ? null : message)} />
						{stale && (
							<div style={styles.stale}>
								<span>
									The file holds <b>{String(value)}</b>, which this node no longer offers.
								</span>
								<Button variant="ghost" small disabled={readonly} onClick={() => reset(path)}>
									Reset
								</Button>
							</div>
						)}
					</PropertyField>
				);
				if (branch) {
					const children = render(branch[1]?.properties, `${key}=${branch[0]}`, under);
					if (children.length > 0) sink.push(<div key={`${key}@branch`} style={styles.branch}>{children}</div>);
				}
				continue;
			}

			// Plain leaves
			let control: ReactNode;
			switch (kind) {
				case 'enum':
					control = <EnumWidget id={id} options={choicesFor(property, [value], allowance)} value={value} ghost={ghost && hasDefault} onChange={(next) => set(path, next)} disabled={readonly} required={required} invalid={Boolean(message)} describedBy={describedBy(message)} />;
					break;
				case 'boolean':
					control = <BooleanWidget id={id} value={value === true} ghost={ghost} onChange={(next) => set(path, next)} disabled={readonly} required={required} invalid={Boolean(message)} describedBy={describedBy(message)} />;
					break;
				case 'array':
					control = <ArrayWidget id={id} property={property} stored={stored} value={Array.isArray(value) ? value : []} ghost={ghost} onChange={(next) => set(path, next)} disabled={readonly} required={required} describedBy={describedBy(message)} allowance={allowance} />;
					break;
				case 'upload':
					control = <UploadWidget id={id} stored={stored} storedSecurely={isStoredSecurely(held, path)} accept={typeof (property.options as Record<string, unknown> | undefined)?.accept === 'string' ? ((property.options as Record<string, unknown>).accept as string) : undefined} onChange={(next) => (next === undefined ? reset(path) : set(path, next))} disabled={readonly} required={required} invalid={Boolean(message)} describedBy={describedBy(message)} />;
					break;
				case 'oauth2': {
					const oauthProvider = oauthProviderOf(title) ?? 'google';
					// Signed in: a grant in the config, or one the connection holds securely (heldSecrets)
					const authenticated = (typeof stored === 'string' && stored.length > 0) || isStoredSecurely(held, path);
					control = <OAuthWidget provider={oauthProvider} authenticated={authenticated} onDisconnect={() => reset(path)} disabled={readonly} />;
					break;
				}
				case 'object':
					// A free-form object leaf edits as JSON; the validator reports a
					// non-object the same way the server would
					control = <TextWidget id={id} type="string" stored={stored === undefined ? undefined : typeof stored === 'string' ? stored : JSON.stringify(stored, null, 2)} defaultValue={hasDefault ? JSON.stringify(property.default) : undefined} multiline onChange={(next) => set(path, parseJsonOrKeep(next))} disabled={readonly} required={required} invalid={Boolean(message)} describedBy={describedBy(message)} />;
					break;
				default: {
					// Text the connection lists exactly: a dropdown of those values, a stored one it does not list kept and marked
					if (listed && allowance) {
						const options: Array<[unknown, string]> = listed.map((entry): [unknown, string] => [entry, entry]);
						if (present && !listed.includes(String(value))) options.unshift([value, `${String(value)} (${notAllowedBy(allowance.connection)})`]);
						control = <EnumWidget id={id} options={options} value={present ? value : undefined} ghost={ghost && hasDefault} onChange={(next) => set(path, next)} disabled={readonly} required={required} invalid={Boolean(message)} describedBy={describedBy(message)} />;
						break;
					}
					// A number the connection narrows: within both the declared and the allowed range
					const bounds = allowance ? rangeOf(allowance.entry) : null;
					const declaredMin = typeof property.minimum === 'number' ? property.minimum : undefined;
					const declaredMax = typeof property.maximum === 'number' ? property.maximum : undefined;
					const minimum = bounds ? Math.max(bounds[0], declaredMin ?? bounds[0]) : declaredMin;
					const maximum = bounds ? Math.min(bounds[1], declaredMax ?? bounds[1]) : declaredMax;
					control = (
						<TextWidget
							id={id}
							type={kind === 'number' || kind === 'integer' ? kind : 'string'}
							stored={stored}
							defaultValue={fallback}
							onChange={(next) => set(path, next)}
							multiline={property.format === 'textarea'}
							secret={isFlagged(property, 'secret')}
							storedSecurely={isStoredSecurely(held, path)}
							onRemove={!readonly && removableSecrets.includes(path) && isStoredSecurely(held, path) ? () => reset(path) : undefined}
							placeholder={choose ? chooseWords(title) : typeof property.placeholder === 'string' ? property.placeholder : undefined}
							minimum={minimum}
							maximum={maximum}
							disabled={readonly}
							required={required}
							invalid={Boolean(message)}
							describedBy={describedBy(message)}
						/>
					);
				}
			}
			sink.push(
				<PropertyField key={key} {...frame}>
					{control}
				</PropertyField>
			);
		}
		return out;
	};

	// --- Expose dialog -------------------------------------------------------
	const exposing: ServiceParamDescriptor | undefined = exposingPath && exposure ? paramDescriptor(ownSchema, exposingPath) : undefined;

	// The fields, built BEFORE the banner is decided: render() is what fills
	// `rendered`, and the banner sits above the fields, so deciding it first
	// would read an empty set and show nothing — the bug this fixes, back
	// again and silent. Order here is load-bearing.
	const fields = render(ownSchema.properties, '');

	// "More options" is open as the person left it; untouched, it is open once
	// a setting under it has held a value other than its default, or shown a
	// problem, and stays open while they clear that value
	if (moreHolds || moreProblem) moreNeeded.current = true;
	const moreOpen = moreToggled ?? moreNeeded.current;

	// What blocks the save with no field to say so. Without this the host's
	// only notice was the `onError` callback, and a host that passes none (the
	// SQL app's connection editor) left the user pressing Save with nothing
	// happening. Not memoised: `rendered` belongs to this render alone.
	//
	// It appears when a field's own message would: at once, except `is
	// required`, which `messageFor` holds back until the field is touched or a
	// save was attempted. A path with no field can never be touched, so a save
	// attempt is the whole of the rule here. Every stored-shape problem — an
	// unknown key, a flat dotted key, a scalar where a group belongs — says
	// something else and so shows on open, which is what a field with such a
	// problem already does. A field another form draws says its own.
	const orphans = blocking.filter((problem) => !rendered.has(problem.path) && !drawnElsewhere?.has(problem.path) && (problem.message !== 'is required' || submitted));

	// WHICH ADVICE each of them gets. Only `unknownKey` means "this node has
	// no such setting": `declaredPaths` holds LEAVES, so a group or a
	// selector branch is not in it, and a stored scalar where such a block
	// belongs ("must be a group of settings") was told to remove a setting
	// the node does declare - and told to delete the value instead of
	// writing it as the block it goes in. The validator marks the unknown
	// key itself (`unknownKey`, walkStored), so the sentence follows that
	// rather than guessing from the path
	const adviceFor = (problem: IConfigProblem): string => {
		if (problem.unknownKey) return ' — this node has no such setting; remove it from the pipeline file.';
		if (declaredPaths.has(problem.path)) return ' — this form does not show that setting.';
		return ' — this setting holds settings of its own: write them nested under it, not as one value.';
	};

	return (
		<div>
			{orphans.length > 0 && (
				<Banner variant="error">
					<div>This configuration cannot be saved, and the settings below are not shown as fields:</div>
					{orphans.map((problem) => (
						<div key={problem.path} style={styles.orphanLine}>
							<b>{problem.path || 'the configuration'}</b> {problem.message}
							{adviceFor(problem)}
						</div>
					))}
				</Banner>
			)}

			{fields}

			{/* The settings few people change (`"advanced": true`), closed until asked for or needed */}
			{more.length > 0 && (
				<Disclosure id={`rr-cfg-more-${nodeId ?? 'node'}`} summary={MORE_OPTIONS} open={moreOpen} onToggle={setMoreToggled}>
					{more}
				</Disclosure>
			)}

			{exposing && exposure && exposingPath && (
				<ExposeNameDialog
					nodeTitle={exposure.nodeTitle}
					descriptor={exposing}
					target={`${exposure.nodeId}.${exposingPath}`}
					parameters={exposure.parameters}
					currentName={Object.entries(exposure.parameters).find(([, target]) => target === `${exposure.nodeId}.${exposingPath}`)?.[0]}
					describeTarget={exposure.describeTarget}
					onExpose={(name) => {
						exposure.onExpose(exposingPath, name);
						setExposingPath(null);
					}}
					onRemove={() => {
						exposure.onUnexpose(exposingPath);
						setExposingPath(null);
					}}
					onClose={() => setExposingPath(null)}
				/>
			)}
		</div>
	);
});

export default NodeConfigForm;

// =============================================================================
// Helpers
// =============================================================================

/** Parses JSON typed into an object leaf; keeps the text while it does not parse. */
function parseJsonOrKeep(text: unknown): unknown {
	if (typeof text !== 'string') return text;
	try {
		return JSON.parse(text);
	} catch {
		return text;
	}
}
