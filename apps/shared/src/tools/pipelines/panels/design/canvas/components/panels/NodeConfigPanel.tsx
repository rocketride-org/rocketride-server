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
 *   2. **Connection** — for a node that takes one, the shell's Connection
 *      field over the config's `connection` name; it and the Save message
 *      open the shell's connection pane, which stacks over this panel.
 *   3. **Configuration** — the shared NodeConfigForm over the service's
 *      resolved `properties` (plan §5.6.5): ghost defaults, selector
 *      recursion, inline descriptor validation, the expose chip.
 *
 * This panel OWNS the pipeline's `parameters` map on behalf of the form (plan
 * §5.5): the chip's naming popup writes `publicName → nodeId.path` through the
 * graph context, and the map rides the project document.
 *
 * On save:
 *   1. The form validates with the server's rules; a failure stays in the form.
 *   2. The config, with the connection name when the node takes one, is
 *      written to the node and validated server-side (single-component
 *      payload). The server's word on the node's connection is kept for its
 *      gear.
 *   3. When the node's connection cannot serve it (the one check the gear
 *      uses, `nodeSaveVerdictOf`), the panel stays open with the sentence and
 *      the button that opens the connection pane; a raised refusal of the
 *      validation is read the same way, from its entries. Then the
 *      validation's errors keep it open in the error banner. A warning
 *      refuses nothing: the host is notified and the panel closes.
 * A node that takes a connection and has no other setting still shows the
 * panel, with the Connection field and Save.
 *
 * A value still stored under a credential's field (a config from before the
 * field moved to the connection) fails neither check: the node keeps it, and
 * its red gear stays, as the server's resolver refuses it, until the pipeline
 * file no longer holds it. The connection's own fields are never drawn here.
 *
 * The connection pane signs in a sign-in connection with the canvas's OAuth
 * environment, provided around the Connection field; a sign-in's return that
 * VS Code pushes down (`pendingOAuthTokens`) is handed to the sign-in waiting
 * for it there.
 */

import { ReactElement, useRef, useState, useEffect, useMemo, useCallback, CSSProperties } from 'react';

import { IService, IServiceCatalog, IValidatePipelinePayload } from '../../types';
import { Icon } from '../../util/Icon';

import { useFlowGraph } from '../../context/FlowGraphContext';
import type { FlowNode } from '../../context/FlowGraphContext';
import { useFlowProject } from '../../context/FlowProjectContext';
import { useFlowPreferences } from '../../context/FlowPreferencesContext';
import { useFlowConnections } from '../../context/FlowConnectionsContext';
import { getComponentFromNode } from '../../util/graph';

import { useSignInReturns } from './useSignInReturns';
import { formProblemsText } from './formProblemsText';
import { NodeConnectionField } from './NodeConnectionField';
import { allowedFor, connectionActionOf, connectionNameOf, credentialEntryOf, credentialsOf, nodeConnectionProblem, nodeSaveVerdictOf, standingRefusal, withConnectionDefaults, withConnectionName } from '../../../../../connectionCheck';
import { sentenceOf } from '../../../../../authRequired';
import type { IConnectionAction, IServerWord } from '../../../../../connectionCheck';
import { Banner, Button, ConfirmDialog, DetailPanel, NodeConfigForm, OAuthEnvProvider, PIPELINE_SCHEMA_VERSION, commonStyles, constantMarkers, credentialsDeclOf, hasConfigurableSchema, takesConnection, validateConfig, withoutCredentialFields, withoutStaleCredentialValues } from 'shell';
import type { ConnectionPaneRequest, IConfigProblem, IConfigTree, IConnection, INodeConfigExposure, INodeConfigFormHandle, INodeSchema } from 'shell';

// =============================================================================
// Constants
// =============================================================================

/** Initial drawer width; the stock resize handle takes it from here. */
const PANEL_WIDTH = 460;

/** Workspace-preference key the drawer width is remembered under. */
const WIDTH_PERSIST_KEY = 'panelDetailConfigWidth';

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

	// The connection's sentence beside the button that opens the pane.
	noticeRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
	} as CSSProperties,

	noticeText: {
		flex: 1,
		minWidth: 0,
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
};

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
	const { servicesJson, requestNodeSchema, handleValidatePipeline, pendingOAuthTokens, clearPendingOAuthTokens, oauth2RootUrl, oauthReturnUrl, onOpenExternal } = useFlowProject();

	// The OAuth environment a sign-in connection's Sign in reads in the
	// connection pane, from the flow project context
	const oauthEnv = useMemo(() => ({ oauth2RootUrl: oauth2RootUrl ?? '', oauthReturnUrl: oauthReturnUrl ?? '', ...(onOpenExternal ? { onOpenExternal } : {}) }), [oauth2RootUrl, oauthReturnUrl, onOpenExternal]);

	// A sign-in's return VS Code pushes down reaches the sign-in waiting for it
	useSignInReturns(pendingOAuthTokens, clearPendingOAuthTokens);

	// The drawer width rides the shared PrefsContext (provided by the canvas) via
	// DetailPanel's persistKey — the same workspace store, no per-panel adapter.
	const { isLocked, isReadonly } = useFlowPreferences();

	// The connections the person can see, and where the server's word on this
	// node's connection is kept for its gear
	const { connections, noteValidation } = useFlowConnections();

	// --- Annotation detection -----------------------------------------------
	const isAnnotation = node.data.provider === 'annotation';

	// --- Service lookup -----------------------------------------------------
	const service: IService | undefined = (servicesJson as IServiceCatalog)?.[node.data.provider];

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
	const [isDirty, setIsDirty] = useState(false);
	const [isSubmitting, setIsSubmitting] = useState(false);
	const [validationError, setValidationError] = useState<string | null>(null);
	// Footer-Cancel discard confirm (the DetailPanel guards X / Escape itself;
	// the footer Cancel routes through this local gate per the standard).
	const [confirmDiscard, setConfirmDiscard] = useState(false);

	// --- Connection state -----------------------------------------------------
	// The name the node gives, held beside the form's tree (the form edits the
	// node's own settings only); the connection pane's screen while it is
	// open; the config a Save wrote and the server's word on it.
	const [connectionName, setConnectionName] = useState<string | undefined>(() => connectionNameOf(node.data.config));
	const [paneRequest, setPaneRequest] = useState<ConnectionPaneRequest | null>(null);
	// The server's own refusal rides along when the check could not word it (connections still loading), with
	// the connections that Save saw
	const [savedCheck, setSavedCheck] = useState<{ config: IConfigTree; word?: IServerWord; refusal?: { text: string; action: IConnectionAction | null }; seen?: readonly IConnection[] | null } | null>(null);

	// The node's service as the connection rules read it, and its config as
	// the panel holds it, the name included
	const connectionService = useMemo(() => credentialsOf(service), [service]);
	const liveConfig = useMemo(() => withConnectionName(config, connectionName), [config, connectionName]);
	const takesOne = !isAnnotation && takesConnection(connectionService, liveConfig);
	// What the named connection allows: the node's fields offer only that
	const allowed = useMemo(() => (takesOne ? allowedFor(connectionService, liveConfig, connections) : undefined), [takesOne, connectionService, liveConfig, connections]);

	// What stops the saved connection from serving the node, by the one check
	// the gear uses: it clears as the gear does when the connections change
	const checked = savedCheck ? nodeConnectionProblem(connectionService, savedCheck.config, connections, savedCheck.word) : null;
	// Its sentence and button, else the server's refusal the check could not word, until the connections change
	const connectionNotice = checked ? { text: sentenceOf(checked.text), action: connectionActionOf(checked, connectionService?.credentials?.type ?? '', connectionName, node.data.provider, connectionService?.credentials?.credentialModes) } : standingRefusal(savedCheck, connections);

	/**
	 * The Connection field (or the pane) chose a name: the node gives it once
	 * saved, and its untouched defaults move into what that connection allows.
	 */
	const onConnectionChange = useCallback(
		(name: string) => {
			setConnectionName(name);
			setConfig((was) => withConnectionName(withConnectionDefaults(connectionService, withConnectionName(was, name), connections), undefined));
			setSavedCheck(null);
			setIsDirty(true);
		},
		[connectionService, connections]
	);

	// --- Annotation-specific state ------------------------------------------
	const [annotationContent, setAnnotationContent] = useState(() => {
		const raw = (node.data.config?.content ?? '') as string;
		return raw.replace(/\\n/g, '\n');
	});
	const [bgColor, setBgColor] = useState<string>((node.data.config?.bgColor as string) || 'var(--rr-annotation-bg-default)');
	const [fgColor, setFgColor] = useState<string>((node.data.config?.fgColor as string) || 'var(--rr-text-primary)');

	// --- Initialise state when a different node is selected -----------------
	useEffect(() => {
		const stored = node.data.config ?? {};
		setName(node.data.name ?? '');
		setConfig(stored);
		setConnectionName(connectionNameOf(stored));
		setPaneRequest(null);
		setSavedCheck(null);
		setIsDirty(false);
		setValidationError(null);

		// Sync annotation-specific state
		if (node.data.provider === 'annotation') {
			const raw = (stored.content ?? '') as string;
			setAnnotationContent(raw.replace(/\\n/g, '\n'));
			setBgColor((stored.bgColor as string) || 'var(--rr-annotation-bg-default)');
			setFgColor((stored.fgColor as string) || 'var(--rr-text-primary)');
		}
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [node.id]);

	// --- Form change handler --------------------------------------------------
	const onChange = useCallback((next: IConfigTree) => {
		setConfig(next);
		setIsDirty(true);
	}, []);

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
			parameters,
			onExpose: (path, publicName) => {
				const target = `${node.id}.${path}`;
				// One name per target: drop the previous name of this target, then bind
				const next = Object.fromEntries(Object.entries(parameters).filter(([, candidate]) => candidate !== target));
				next[publicName] = target;
				setParameters(next);
				onContentUpdated();
			},
			onUnexpose: (path) => {
				const target = `${node.id}.${path}`;
				setParameters(Object.fromEntries(Object.entries(parameters).filter(([, candidate]) => candidate !== target)));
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
				setSavedCheck(null);

				// The root constant markers (`mode: Source`) ride beneath the
				// submitted config: a panel opened before the full definition
				// arrived started from a config without them
				const marked = schema ? { ...constantMarkers(schema), ...submitted } : submitted;

				// The connection name rides the config while the node takes a
				// connection; a node whose condition for one no longer holds
				// gives none (the server refuses the key on such a node). An
				// untouched default its connection does not allow is saved as
				// the allowed default the form showed
				const named = withConnectionName(marked, connectionName);
				const next = takesConnection(connectionService, named) ? withConnectionDefaults(connectionService, named, connections) : withConnectionName(marked, undefined);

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
				// credential's fields, which it would refuse as unknown keys.
				// Its word on the node's connection is kept for the gear
				let resp: unknown;
				if (handleValidatePipeline && updatedNode) {
					const component = getComponentFromNode(updatedNode);
					const payload: IValidatePipelinePayload = {
						version: PIPELINE_SCHEMA_VERSION,
						component: { ...component, config: withoutStaleCredentialValues(schema, component.config) },
					};

					resp = await handleValidatePipeline(payload);
					noteValidation(node.id, credentialEntryOf(resp, node.id));
				}

				// The node's connection first, by the one check the gear uses with
				// the server's word just given: one that cannot serve the node keeps
				// the panel open with its sentence and the button that opens the
				// pane; then the validation's errors. A warning refuses nothing
				const verdict = nodeSaveVerdictOf(resp, node.id, connectionService, next, connections, node.data.provider);
				if (verdict.kind === 'connection') {
					setSavedCheck({ config: next, ...(verdict.word ? { word: verdict.word } : { refusal: { text: verdict.text, action: verdict.action }, seen: connections }) });
					return;
				}
				if (verdict.kind === 'errors') throw new Error(verdict.text);

				// Success
				setIsDirty(false);
				onContentUpdated();
				onClose();
			} catch (e: unknown) {
				setValidationError(e instanceof Error ? e.message : String(e));
			} finally {
				setIsSubmitting(false);
			}
		},
		[node.id, name, schema, connectionName, connectionService, connections, updateNode, handleValidatePipeline, noteValidation, onContentUpdated, onClose]
	);

	// --- Save / Cancel routing ----------------------------------------------

	/** Footer [Save]: submit the form when there is a schema; a node that takes a connection and has no other setting saves its name the same way; else write details. */
	const handleSaveClick = useCallback(() => {
		if (schema) {
			formRef.current?.submit();
		} else if (takesOne) {
			void onSubmit(config);
		} else {
			handleSaveDetailsOnly();
		}
	}, [schema, takesOne, config, onSubmit, handleSaveDetailsOnly]);

	/** Footer [Cancel]: discard-confirm when dirty (the standard's ban on silent discard), else close. */
	const handleCancelClick = useCallback(() => {
		if (isDirty) setConfirmDiscard(true);
		else onClose();
	}, [isDirty, onClose]);

	// --- Render -------------------------------------------------------------

	const title = isAnnotation ? 'Note' : (service?.title ?? node.data.provider);
	const saveDisabled = isSubmitting || isLocked;

	// The button the connection notice offers: Add for a missing name or one
	// nothing has, View or Edit for the connection the name found; it opens on this node's choices
	const noticeAction = connectionNotice?.action ?? null;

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

				{/* What stops the saved connection from serving the node, and the one action that fixes it. */}
				{connectionNotice && (
					<div style={styles.bannerWrap}>
						<Banner variant="error">
							<div style={styles.noticeRow}>
								<span style={styles.noticeText}>{connectionNotice.text}</span>
								{noticeAction && !isReadonly && (
									<Button variant="secondary" small onClick={() => setPaneRequest(noticeAction.request)}>
										{noticeAction.label}
									</Button>
								)}
							</div>
						</Banner>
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

				{/* The Connection field first, for a node that takes one, and the
				    connection pane it and the notice open (it stacks over this
				    panel in the same contained scope), under the canvas's OAuth
				    environment so a sign-in connection signs in there. */}
				{!isAnnotation && (
					<OAuthEnvProvider value={oauthEnv}>
						<NodeConnectionField
							service={service}
							provider={node.data.provider}
							config={liveConfig}
							onChange={onConnectionChange}
							paneRequest={paneRequest}
							onPaneRequest={setPaneRequest}
							disabled={isSubmitting || isLocked}
							readOnly={isReadonly}
						/>
					</OAuthEnvProvider>
				)}

				{/* The full definition is still on its way from the host. */}
				{schemaPending && <div style={styles.loading}>Loading configuration…</div>}

				{/* Configuration form — the context-free core (also embeddable by
				    other apps, e.g. sql-ui's connection editor). */}
				{schema && (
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
						exposure={exposure}
						allowed={allowed}
					/>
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
