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
 * NodeConfigPanel — a node's configuration editor, a {@link DetailPanel} record
 * panel that opens directly in its FORM (there is no read-only inspect mode: a
 * node's identity IS its configuration). `contained` anchors it to the canvas
 * surface; the footer follows the record-panel contract — [Save] MATERIALIZES on
 * the first change to the left of a stationary [Cancel], a dirty exit
 * (Cancel / X / Escape) raises the stock discard confirm, and the panel is
 * undismissable while a validate is in flight.
 *
 * Body:
 *   1. **Details** — node name (or, for annotations, content + colours).
 *   2. **Configuration** — the shared NodeConfigForm over the service's
 *      resolved `properties` (plan §5.6.5): ghost defaults, selector
 *      recursion, inline descriptor validation, the expose chip.
 *
 * This panel OWNS the pipeline's `parameters` map on behalf of the form (plan
 * §5.5): the chip's naming popup writes `publicName → nodeId.path` through the
 * graph context, and the map rides the project document.
 *
 * On save:
 *   1. The form validates with the server's rules; a failure stays in the form.
 *   2. The config is written to the node and validated server-side
 *      (single-component payload).
 *   3. On success, the host is notified and the panel closes.
 * A value still stored under a credential's field (a config from before the
 * field moved to the connection) fails neither check: the node keeps it, and
 * its red gear stays, as the server's resolver refuses it, until the pipeline
 * file no longer holds it.
 *
 * OAuth grants arrive out-of-band (page URL on the web, `pendingOAuthTokens`
 * in VS Code) and are written to the node's `oauth2` leaf by PATH.
 *
 * A node that declares a `credentials` block shows none of the connection's
 * fields here: the connection it uses is chosen in Settings › Agent
 * Connections, per person, team and workspace.
 *
 * A node that declares a `probe` (the RocketRide cloud database nodes, which
 * hold no connection: the server reaches their scope's database through its
 * doors) gets a [Test] in the footer. It asks the server, on demand only, to
 * test the door with the form's CURRENT scope word (and graph), as the
 * signed-in person, and shows the result in the shell's connection-Test view.
 * It never saves anything and never runs at save or validate.
 */

import { ReactElement, useRef, useState, useEffect, useMemo, useCallback, CSSProperties } from 'react';

import { IService, IServiceCatalog, IValidatePipelinePayload } from '../../types';
import { Icon } from '../../util/Icon';

import { useFlowGraph } from '../../context/FlowGraphContext';
import type { FlowNode } from '../../context/FlowGraphContext';
import { useFlowProject } from '../../context/FlowProjectContext';
import { useFlowPreferences } from '../../context/FlowPreferencesContext';
import { getComponentFromNode } from '../../util/graph';

import { applyGrantToConfig, buildGoogleGrant, nodeIdFromState, useOAuthCallbacks } from './useOAuthCallbacks';
import { probeDisabled, probeTarget } from './probeTarget';
import { formProblemsText } from './formProblemsText';
import { Banner, Button, ConfirmDialog, ConnectionTestView, DetailPanel, NodeConfigForm, OAuthEnvProvider, PIPELINE_SCHEMA_VERSION, commonStyles, constantMarkers, credentialsDeclOf, dottedNames, effectiveValue, flattenLeaves, getAtPath, hasConfigurableSchema, useClient, validateConfig, withoutCredentialFields, withoutStaleCredentialValues, validationProblemFromResponse } from 'shell';
import type { IConfigProblem, IConfigTree, IConnectionTestResult, INodeConfigExposure, INodeConfigFormHandle, INodeSchema } from 'shell';
import { entryFor, requiredOf, targetMap, targetOf } from 'shared/tools/pipelines/panels/params/parameterTarget';

// =============================================================================
// Constants
// =============================================================================

/** Initial drawer width; the stock resize handle takes it from here. */
const PANEL_WIDTH = 460;

/** Workspace-preference key the drawer width is remembered under. */
const WIDTH_PERSIST_KEY = 'panelDetailConfigWidth';

/** The scope a door Test runs for when the node's scope field is empty: the probe's default, as the nodes read it. */
const PROBE_DEFAULT_SCOPE = '@org';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	// Service-icon avatar filling the DetailPanel's 42px round slot.
	avatar: {
		width: '100%',
		height: '100%',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		background: 'var(--rr-bg-surface-alt)',
	} as CSSProperties,

	avatarIcon: {
		width: 22,
		height: 22,
	} as CSSProperties,

	// Spacing wrapper for the in-panel error Banner at the top of the body.
	bannerWrap: {
		marginBottom: 12,
	} as CSSProperties,

	// One labelled field block.
	field: {
		marginBottom: 14,
	} as CSSProperties,

	fieldLabel: {
		...commonStyles.labelUppercase,
		display: 'block',
		marginBottom: 5,
	} as CSSProperties,

	// Annotation content textarea (grows vertically only).
	textarea: {
		...commonStyles.inputField,
		minHeight: 90,
		resize: 'vertical',
	} as CSSProperties,

	// Annotation colour-picker row.
	colorRow: {
		display: 'flex',
		gap: 16,
		alignItems: 'flex-end',
	} as CSSProperties,

	colorInput: {
		width: '100%',
		height: 32,
		border: '1px solid var(--rr-border-input)',
		borderRadius: 5,
		cursor: 'pointer',
		padding: 0,
		background: 'var(--rr-bg-input)',
	} as CSSProperties,

	// "Loading configuration…" while the full definition is fetched.
	loading: {
		...commonStyles.textMuted,
		padding: '12px 0',
	} as CSSProperties,

	// The door Test's result, under the form.
	probeWrap: {
		marginTop: 14,
	} as CSSProperties,

	// Who the Test ran as and which database that reaches, above its result.
	probeWho: {
		...commonStyles.textMuted,
		fontSize: 12,
		marginBottom: 6,
	} as CSSProperties,
};

// =============================================================================
// Door Test helpers
// =============================================================================

/**
 * The value a door Test sends for one config key: the form's current value, else the field's default.
 *
 * @param schema - The node's schema (undefined until the full definition lands).
 * @param config - The form's current config.
 * @param key - The config key the node's `probe` names.
 * @returns The value as a string; '' when unset or not a string.
 */
function probeValue(schema: INodeSchema | undefined, config: IConfigTree, key: string): string {
	const leaf = flattenLeaves(schema?.properties).find((entry) => entry.path === key);
	const value = leaf ? effectiveValue(config, leaf.property, dottedNames(schema?.properties)) : getAtPath(config, key);
	return typeof value === 'string' ? value : '';
}

// =============================================================================
// Props
// =============================================================================

/** Props for {@link NodeConfigPanel}. */
interface INodeConfigPanelProps {
	/** The live ReactFlow node being edited. */
	node: FlowNode;
	/** Close the panel. */
	onClose: () => void;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the node configuration drawer.
 *
 * @param props - {@link INodeConfigPanelProps}.
 * @returns The DetailPanel drawer element.
 */
export default function NodeConfigPanel({ node, onClose }: INodeConfigPanelProps): ReactElement {
	const formRef = useRef<INodeConfigFormHandle | null>(null);

	// --- Context ------------------------------------------------------------
	const { nodes, updateNode, onContentUpdated, parameters, setParameters } = useFlowGraph();
	const { servicesJson, requestNodeSchema, handleValidatePipeline, pendingOAuthTokens, clearPendingOAuthTokens, oauth2RootUrl, oauthReturnUrl, onOpenExternal, onOpenLink } = useFlowProject();

	// The OAuth environment the form's consent-flow widgets consume — the
	// canvas bridges its project context into the form's minimal contract.
	const oauthEnv = useMemo(() => ({ oauth2RootUrl: oauth2RootUrl ?? '', oauthReturnUrl: oauthReturnUrl ?? '', ...(onOpenExternal ? { onOpenExternal } : {}), ...(onOpenLink ? { onOpenLink } : {}) }), [oauth2RootUrl, oauthReturnUrl, onOpenExternal, onOpenLink]);

	// The drawer width rides the shared PrefsContext (provided by the canvas) via
	// DetailPanel's persistKey — the same workspace store, no per-panel adapter.
	const { isLocked } = useFlowPreferences();

	// --- Annotation detection -----------------------------------------------
	const isAnnotation = node.data.provider === 'annotation';

	// --- Service lookup -----------------------------------------------------
	const service: IService | undefined = (servicesJson as IServiceCatalog)?.[node.data.provider];

	// --- OAuth callback helpers (context-free) ------------------------------
	const { readGrantFromUrl, clearSecureParamsFromUrl } = useOAuthCallbacks();

	// --- Schema from the service catalog ------------------------------------
	// The bulk catalog is summary-only: request the full definition and render
	// the form once `properties` lands. A definition with nothing to edit
	// renders no form at all; a connection's own fields (a `credentials`
	// block's) are not the node's to edit, so they do not count.
	const schema = useMemo((): INodeSchema | undefined => {
		if (isAnnotation || !service?.properties) return undefined;
		const credentials = credentialsDeclOf(service);
		const declared: INodeSchema = { properties: service.properties, params: service.params, ...(credentials ? { credentials } : {}) };
		if (!hasConfigurableSchema(withoutCredentialFields(declared))) return undefined;
		return declared;
	}, [service, isAnnotation]);
	const schemaPending = !isAnnotation && Boolean(service) && !service?.properties;
	useEffect(() => {
		if (schemaPending) requestNodeSchema(node.data.provider);
	}, [schemaPending, node.data.provider, requestNodeSchema]);

	// --- Form state ---------------------------------------------------------
	const [name, setName] = useState(node.data.name ?? '');
	const [config, setConfig] = useState<IConfigTree>(node.data.config ?? {});
	// The latest local config for the asynchronous OAuth callbacks: a grant
	// lands on top of edits made while the sign-in was pending, never under them
	const configRef = useRef(config);
	configRef.current = config;
	const [isDirty, setIsDirty] = useState(false);
	const [isSubmitting, setIsSubmitting] = useState(false);
	const [validationError, setValidationError] = useState<string | null>(null);
	// Footer-Cancel discard confirm (the DetailPanel guards X / Escape itself;
	// the footer Cancel routes through this local gate per the standard).
	const [confirmDiscard, setConfirmDiscard] = useState(false);

	// --- Door Test state ----------------------------------------------------
	// The client the Test asks through (null until connected), the result with
	// the scope word it ran for, and whether one is in flight
	const client = useClient();
	const probe = isAnnotation ? undefined : service?.probe;
	const [probeResult, setProbeResult] = useState<{ word: string; result: IConnectionTestResult } | null>(null);
	const [isProbing, setIsProbing] = useState(false);
	// Bumped by each Test, edit, node switch and connection change: an answer that comes back after
	// one of them is for values no longer in the form, and is dropped
	const probeSeq = useRef(0);
	const retireProbe = useCallback(() => {
		probeSeq.current += 1;
		setProbeResult(null);
		setIsProbing(false);
	}, []);
	// A Test answers for the connection it ran on: a disconnect or reconnect changes `client`, so it is retired
	useEffect(() => {
		retireProbe();
	}, [client, retireProbe]);

	// --- Annotation-specific state ------------------------------------------
	const [annotationContent, setAnnotationContent] = useState(() => {
		const raw = (node.data.config?.content ?? '') as string;
		return raw.replace(/\\n/g, '\n');
	});
	const [bgColor, setBgColor] = useState<string>((node.data.config?.bgColor as string) || 'var(--rr-annotation-bg-default)');
	const [fgColor, setFgColor] = useState<string>((node.data.config?.fgColor as string) || 'var(--rr-text-primary)');

	// --- Persist an OAuth grant to the node and notify the host -------------
	// The grant is written straight to the node (no Save step: the user just
	// came back from the broker) and its validity recomputed, so a node that
	// was red only for the missing grant clears. The local form gets the same
	// grant over its unsaved edits, which stay unsaved. onContentUpdated runs
	// after React has flushed the node update so the serializer snapshots it.
	const persistGrant = useCallback(
		(apply: (config: IConfigTree) => IConfigTree) => {
			const persisted = apply(node.data.config ?? {});
			const problems = schema ? validateConfig(schema, persisted, node.data.provider) : [];
			setConfig(apply(configRef.current));
			updateNode(node.id, { config: persisted, formDataErrors: problems.length > 0 ? problems : undefined, formDataValid: problems.length === 0 });
			queueMicrotask(() => requestAnimationFrame(() => onContentUpdated()));
		},
		[node.id, node.data.config, schema, updateNode, onContentUpdated]
	);

	// --- Initialise state when a different node is selected -----------------
	useEffect(() => {
		const stored = node.data.config ?? {};
		setName(node.data.name ?? '');
		setConfig(stored);
		setIsDirty(false);
		setValidationError(null);
		retireProbe();

		// Sync annotation-specific state
		if (node.data.provider === 'annotation') {
			const raw = (stored.content ?? '') as string;
			setAnnotationContent(raw.replace(/\\n/g, '\n'));
			setBgColor((stored.bgColor as string) || 'var(--rr-annotation-bg-default)');
			setFgColor((stored.fgColor as string) || 'var(--rr-text-primary)');
		}
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [node.id]);

	// --- Apply a grant returned in the page URL (web hosts) ------------------
	// Needs the schema (the grant is written by the oauth2 leaf's path), so it
	// waits for the full definition when the panel opened on a summary.
	const urlGrantApplied = useRef(false);
	useEffect(() => {
		if (urlGrantApplied.current || !schema) return;
		const grant = readGrantFromUrl();
		if (!grant) return;
		// A grant the broker addressed to another node stays in the URL for
		// that node's panel; malformed or absent state falls through to this one
		if (grant.nodeId && grant.nodeId !== node.id) return;
		// updateNode silently no-ops on a locked graph: keep the grant in the
		// URL and say so; unlocking re-runs this effect and applies it
		if (isLocked) {
			setValidationError('The canvas is locked. Unlock it to apply the sign-in tokens.');
			return;
		}
		setValidationError(null);
		urlGrantApplied.current = true;
		// Consume the callback NOW: the panel is keyed by node, so a node switch
		// before a deferred cleanup would hand the same grant to the next panel
		clearSecureParamsFromUrl();
		persistGrant((current) => applyGrantToConfig(schema, current, grant));
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [schema, node.id, isLocked]);

	// --- Apply a grant delivered out-of-band by the host (VS Code) ----------
	// Web hosts return tokens in the page URL (handled above); VS Code can't
	// receive a web redirect, so the host intercepts the broker's deep link and
	// pushes the tokens down via `pendingOAuthTokens`. Apply them to the node
	// that started the login, then clear so they aren't re-applied.
	useEffect(() => {
		if (!pendingOAuthTokens || !schema) return;
		const { tokens, state } = pendingOAuthTokens;

		// Brokers echo the originating node_id in `state`; ignore tokens meant
		// for another node. Malformed state falls through to the open panel.
		const targetNodeId = nodeIdFromState(state);
		if (targetNodeId && targetNodeId !== node.id) return;

		// updateNode silently no-ops on a locked graph — surface it and keep
		// the tokens pending; unlocking re-runs this effect and applies them.
		if (isLocked) {
			setValidationError('The canvas is locked. Unlock it to apply the sign-in tokens.');
			return;
		}
		setValidationError(null);

		const grant = buildGoogleGrant(tokens, state, oauth2RootUrl ?? '');
		if (grant) persistGrant((current) => applyGrantToConfig(schema, current, grant));
		clearPendingOAuthTokens?.();
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [pendingOAuthTokens, node.id, isLocked, schema]);

	// --- Form change handler --------------------------------------------------
	const onChange = useCallback((next: IConfigTree) => {
		setConfig(next);
		setIsDirty(true);
		// A Test's result is for the values it ran with: an edit retires it
		retireProbe();
	}, [retireProbe]);

	// --- Form error handler ----------------------------------------------------
	const onError = useCallback(
		(problems: IConfigProblem[]) => {
			updateNode(node.id, { formDataErrors: problems, formDataValid: false });
			// A key the schema does not declare has no field to show it, so the text names it
			setValidationError(formProblemsText(problems));
		},
		[node.id, updateNode]
	);

	// --- Expose chip: this panel owns the parameters map (plan §5.5) -----------
	const exposure = useMemo((): INodeConfigExposure | undefined => {
		if (isAnnotation) return undefined;
		const catalog = servicesJson as IServiceCatalog;
		return {
			nodeId: node.id,
			nodeTitle: name || service?.title || node.data.provider,
			// The chip binds NAMES; what the pipeline asks of a caller
			// (`required`) is the API Params page's column, so the shell is
			// given the targets alone and the flag is preserved below
			parameters: targetMap(parameters),
			onExpose: (path, publicName) => {
				const target = `${node.id}.${path}`;
				// One name per target: drop the previous name of this target, then
				// bind — keeping whatever that name asked of a caller, so renaming
				// an exposure does not quietly make a required parameter optional
				const previous = Object.entries(parameters).find(([, candidate]) => targetOf(candidate) === target);
				const next = Object.fromEntries(Object.entries(parameters).filter(([, candidate]) => targetOf(candidate) !== target));
				next[publicName] = entryFor(target, requiredOf(previous?.[1]));
				setParameters(next);
				onContentUpdated();
			},
			onUnexpose: (path) => {
				const target = `${node.id}.${path}`;
				setParameters(Object.fromEntries(Object.entries(parameters).filter(([, candidate]) => targetOf(candidate) !== target)));
				onContentUpdated();
			},
			describeTarget: (target) => {
				const [targetNodeId, ...rest] = target.split('.');
				const owner = nodes.find((candidate) => candidate.id === targetNodeId);
				const ownerTitle = owner?.data.name || catalog?.[owner?.data.provider ?? '']?.title || targetNodeId;
				return `${ownerTitle} · ${rest.join('.')}`;
			},
		};
	}, [isAnnotation, node.id, node.data.provider, name, service, parameters, setParameters, onContentUpdated, nodes, servicesJson]);

	// --- Save: details only (no schema) ------------------------------------
	const handleSaveDetailsOnly = useCallback(() => {
		if (isAnnotation) {
			updateNode(node.id, {
				name: name || undefined,
				config: {
					...node.data.config,
					content: annotationContent,
					bgColor,
					fgColor,
				},
			});
		} else {
			updateNode(node.id, {
				name: name || undefined,
			});
		}
		setIsDirty(false);
		onContentUpdated();
		onClose();
	}, [node.id, node.data.config, name, isAnnotation, annotationContent, bgColor, fgColor, updateNode, onContentUpdated, onClose]);

	// --- Save: full form with server validation ----------------------------
	const onSubmit = useCallback(
		async (submitted: IConfigTree) => {
			setIsSubmitting(true);
			try {
				setValidationError(null);

				// The root constant markers (`mode: Source`) ride beneath the
				// submitted config: a panel opened before the full definition
				// arrived started from a config without them
				const next = schema ? { ...constantMarkers(schema), ...submitted } : submitted;

				// Write to node. The flags take the canvas's own verdict: a value
				// left under a credential's field passed the form but the
				// server's resolver still refuses it, so its red gear stays
				const problems = schema ? validateConfig(schema, next, node.data.provider) : [];
				const updatedNode = updateNode(node.id, {
					config: next,
					formDataErrors: problems.length > 0 ? problems : undefined,
					formDataValid: problems.length === 0,
					name: name || undefined,
				});

				// Server-side validation — a single-component payload (the
				// validate endpoint accepts it alongside a full pipeline). The
				// server checks the config without the values left under a
				// credential's fields, which it would refuse as unknown keys
				if (handleValidatePipeline && updatedNode) {
					const component = getComponentFromNode(updatedNode);
					const payload: IValidatePipelinePayload = {
						version: PIPELINE_SCHEMA_VERSION,
						component: { ...component, config: withoutStaleCredentialValues(schema, component.config) },
					};

					const resp = await handleValidatePipeline(payload);
					const problem = validationProblemFromResponse(resp);
					if (problem) throw new Error(problem);
				}

				// Success
				setIsDirty(false);
				clearSecureParamsFromUrl();
				onContentUpdated();
				onClose();
			} catch (e: unknown) {
				setValidationError(e instanceof Error ? e.message : String(e));
			} finally {
				setIsSubmitting(false);
			}
		},
		[node.id, name, schema, updateNode, handleValidatePipeline, clearSecureParamsFromUrl, onContentUpdated, onClose]
	);

	// --- Save / Cancel routing ----------------------------------------------

	/** Footer [Save]: submit the form when there is a schema, else write details. */
	const handleSaveClick = useCallback(() => {
		if (schema) {
			formRef.current?.submit();
		} else {
			handleSaveDetailsOnly();
		}
	}, [schema, handleSaveDetailsOnly]);

	/** Footer [Cancel]: discard-confirm when dirty (the standard's ban on silent discard), else close. */
	const handleCancelClick = useCallback(() => {
		if (isDirty) setConfirmDiscard(true);
		else onClose();
	}, [isDirty, onClose]);

	/**
	 * Footer [Test]: the node's door, tested on demand with the form's CURRENT
	 * scope word (and graph), as the signed-in person. Nothing is saved: the
	 * node and its config are left exactly as they are.
	 */
	const handleProbeClick = useCallback(async () => {
		if (!probe || !client) return;
		// The scope word goes exactly as stored, never trimmed: the server reads it as the run would, so a
		// word the node would refuse at save or start fails the Test too. An empty scope is the node's
		// default, @org (a pipe's empty scope converts to @org), never the door's empty word (the caller's
		// own): it is left out, so the probe takes its default, @org, and the line under the result names
		// the word actually tested
		const typed = probeValue(schema, config, probe.scope);
		const word = typed || PROBE_DEFAULT_SCOPE;
		const graph = probe.graph ? probeValue(schema, config, probe.graph) : '';
		const seq = ++probeSeq.current;
		setProbeResult(null);
		setIsProbing(true);
		let result: IConnectionTestResult;
		try {
			result = await client.doors.probe({ door: probe.door, ...(typed ? { scope: typed } : {}), ...(graph ? { graph } : {}) });
		} catch (e: unknown) {
			// The request itself failed (the connection, an older server): a failed Test in its words
			result = { ok: false, message: e instanceof Error ? e.message : String(e) };
		}
		// Only the latest Test, for the values still in the form, lands
		if (seq !== probeSeq.current) return;
		setProbeResult({ word, result });
		setIsProbing(false);
	}, [probe, client, schema, config]);

	// --- Render -------------------------------------------------------------

	const title = isAnnotation ? 'Note' : (service?.title ?? node.data.provider);
	const saveDisabled = isSubmitting || isLocked;

	return (
		<>
			<DetailPanel
				open
				contained
				onClose={onClose}
				title={title}
				subtitle={isAnnotation ? undefined : node.data.provider}
				avatar={!isAnnotation && service?.icon ? <div style={styles.avatar}><Icon name={service.icon} width={22} height={22} style={styles.avatarIcon} /></div> : undefined}
				editing
				dirty={isDirty}
				busy={isSubmitting}
				onExitMode={onClose}
				width={PANEL_WIDTH}
				persistKey={WIDTH_PERSIST_KEY}
				footer={
					<>
						{/* [Test] for a node that declares a door probe: on demand, never at save. It waits for the
						    full definition, whose defaults (the graph's name) the Test sends for an unset field. */}
						{probe && (
							<Button variant="secondary" small disabled={probeDisabled({ connected: Boolean(client), probing: isProbing, submitting: isSubmitting, definitionPending: schemaPending })} onClick={() => { void handleProbeClick(); }}>
								{isProbing ? 'Testing…' : 'Test'}
							</Button>
						)}
						{/* [Save] materializes on the first change, left of the stationary [Cancel]. */}
						{isDirty && (
							<Button variant="primary" small disabled={saveDisabled} onClick={handleSaveClick}>
								{isSubmitting ? 'Validating…' : 'Save'}
							</Button>
						)}
						<Button variant="ghost" small disabled={isSubmitting} onClick={handleCancelClick}>
							Cancel
						</Button>
					</>
				}
			>
				{/* In-panel error surface (interaction standard): a stock Banner at the top of the body. */}
				{validationError && (
					<div style={styles.bannerWrap}>
						<Banner variant="error">{validationError}</Banner>
					</div>
				)}

				{/* Node name field */}
				{!isAnnotation && (
					<div style={styles.field}>
						<label style={styles.fieldLabel} htmlFor="rr-node-name">
							Node Name
						</label>
						<input
							id="rr-node-name"
							style={commonStyles.inputField}
							value={name}
							placeholder={service?.title}
							onChange={(e) => {
								setName(e.target.value);
								setIsDirty(true);
							}}
							data-rr-autofocus="true"
						/>
					</div>
				)}

				{/* Annotation-specific fields */}
				{isAnnotation && (
					<>
						<div style={styles.field}>
							<label style={styles.fieldLabel} htmlFor="rr-note-content">
								Content (Markdown)
							</label>
							<textarea
								id="rr-note-content"
								style={styles.textarea}
								value={annotationContent}
								placeholder="Enter markdown content..."
								onChange={(e) => {
									setAnnotationContent(e.target.value);
									setIsDirty(true);
								}}
								data-rr-autofocus="true"
							/>
						</div>
						<div style={styles.colorRow}>
							<div style={{ flex: 1 }}>
								<label style={styles.fieldLabel} htmlFor="rr-note-bg">
									Background
								</label>
								<input
									id="rr-note-bg"
									type="color"
									value={bgColor}
									style={styles.colorInput}
									onChange={(e) => {
										setBgColor(e.target.value);
										setIsDirty(true);
									}}
								/>
							</div>
							<div style={{ flex: 1 }}>
								<label style={styles.fieldLabel} htmlFor="rr-note-fg">
									Text Color
								</label>
								<input
									id="rr-note-fg"
									type="color"
									value={fgColor}
									style={styles.colorInput}
									onChange={(e) => {
										setFgColor(e.target.value);
										setIsDirty(true);
									}}
								/>
							</div>
						</div>
					</>
				)}

				{/* The full definition is still on its way from the host. */}
				{schemaPending && <div style={styles.loading}>Loading configuration…</div>}

				{/* Configuration form — the context-free core (also embeddable by
				    other apps, e.g. sql-ui's connection editor). Its one host
				    coupling is fed here: the OAuth env from the flow project
				    context so the consent-flow widgets work on the canvas. */}
				{schema && (
					<OAuthEnvProvider value={oauthEnv}>
						<NodeConfigForm
							key={node.id}
							ref={formRef}
							schema={schema}
							config={config}
							onChange={onChange}
							onSubmit={(next) => { void onSubmit(next); }}
							onError={onError}
							disabled={isSubmitting || isLocked}
							provider={node.data.provider}
							nodeId={node.id}
							nodeName={name || undefined}
							exposure={exposure}
						/>
					</OAuthEnvProvider>
				)}

				{/* The door Test's result: who it ran as and what that reaches, then the shell's Test view. */}
				{probe && probeResult && (
					<div style={styles.probeWrap}>
						<div style={styles.probeWho}>
							Tested as you ({probeResult.word} → {probeTarget(probeResult.word)})
						</div>
						<ConnectionTestView typeLabel={title} result={probeResult.result} />
					</div>
				)}
			</DetailPanel>

			{/* Footer-Cancel discard confirm (stock dialog, same copy as the
			    DetailPanel's own X / Escape guard). */}
			{confirmDiscard && (
				<ConfirmDialog
					title="Discard changes?"
					message="Your unsaved changes will be lost."
					confirmLabel="Discard"
					cancelLabel="Keep Editing"
					destructive
					onConfirm={() => {
						setConfirmDiscard(false);
						onClose();
					}}
					onCancel={() => setConfirmDiscard(false)}
				/>
			)}
		</>
	);
}
