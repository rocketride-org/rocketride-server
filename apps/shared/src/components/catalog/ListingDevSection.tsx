// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FOR DEVELOPERS: an agent's API on its listing page
// =============================================================================
//
// The agent's address, the sources a run starts at (each with its endpoint
// dialog) and the parameters a call may set, as quiet fact rows. Read with
// client.interfaces() for the agent shown: one read on the server, no engine
// started. An app, an agent whose read failed and one that lists nothing
// show no section.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { getShellApi } from 'shell';
import type { AppManifestEntry } from 'shell';
import { agentApi, type AgentApi, type ApiRow } from './agentApi';
import { canLaunchEntry, isAgentEntry, type LaunchSurface } from './agentEntry';
import EndpointInfoModal from '../../tools/pipelines/components/pipeline-actions/EndpointInfoModal';
import { mintEndpointKey } from '../../tools/pipelines/components/pipeline-actions/endpointKey';
import { openToolLabel } from '../../tools/pipelines/components/pipeline-actions/openTool';
import { publishedSourceEndpoint } from '../../tools/pipelines/components/pipeline-actions/sourceEndpoint';

const { ConnectionManager } = getShellApi();

/** Props for {@link ListingDevSection}. */
export interface IListingDevSectionProps {
	/** The listing's entry. */
	app: AppManifestEntry;
}

/**
 * An agent's API as the listing page's "For developers" section.
 *
 * @param props - {@link IListingDevSectionProps}.
 * @returns The section, or null for an app or an agent with no API to show.
 */
export function ListingDevSection({ app }: IListingDevSectionProps): React.ReactElement | null {
	// The answer is kept with the address it was asked for, so an API is only shown for its own entry
	const address = isAgentEntry(app) && app.pipe ? app.pipe : null;
	const [fetched, setFetched] = useState<{ address: string; api: AgentApi | null } | null>(null);
	useEffect(() => {
		if (!address) return;
		const client = ConnectionManager.getInstance().getClient();
		if (!client || !client.isAttached()) return;
		let alive = true;
		client
			.interfaces(address)
			.then((answer) => { if (alive) setFetched({ address, api: agentApi(answer, address) }); })
			.catch(() => { if (alive) setFetched({ address, api: null }); });
		return () => { alive = false; };
	}, [address]);
	const api = address && fetched?.address === address ? fetched.api : null;

	// The source whose endpoint dialog is open; a chat or dropper source opens in its app from it
	const [endpointRow, setEndpointRow] = useState<ApiRow | null>(null);
	useEffect(() => setEndpointRow(null), [address]);
	const endpointTool = useMemo(() => {
		if (!canLaunchEntry(getShellApi() as LaunchSurface, app)) return undefined;
		const info = endpointRow ? publishedSourceEndpoint(endpointRow) : null;
		const toolId = info?.['open-tool'];
		return toolId && info?.nodeId && info.address ? { appId: toolId, nodeId: info.nodeId, address: info.address, label: openToolLabel(toolId, info['button-text']) } : undefined;
	}, [endpointRow, app]);
	const openTool = useCallback((appId: string, at: string) => {
		ConnectionManager.getInstance().emit('shell:switchApp', { appId, params: { pipe: at } });
	}, []);
	const exampleParams = useMemo(() => (api?.parameters ?? []).map((p) => ({ name: p.name, value: p.example })), [api]);
	const createEndpointKey = useCallback((at: string) => {
		const client = ConnectionManager.getInstance().getClient();
		if (!client) return Promise.reject(new Error('Not connected'));
		return mintEndpointKey(client, at);
	}, []);

	if (!api) return null;

	return (
		<section className="rr-dk-pp-sec">
			<h2>For developers</h2>
			<dl className="rr-dk-pp-dev">
				<div className="rr-dk-pp-fact">
					<dt>Address</dt>
					<dd><code>{api.address}</code></dd>
				</div>
				{api.sources.map((row) => (
					<div className="rr-dk-pp-fact" key={`${row.address}/${row.nodeId}`}>
						<dt>{row.name}</dt>
						<dd>
							<div><code>{row.address}</code></div>
							<div className="rr-dk-pp-quiet">{['Source', ...row.interfaces].join(' · ')}</div>
							{publishedSourceEndpoint(row) && (
								<div>
									<button type="button" className="rr-dk-ct-btn" onClick={() => setEndpointRow(row)}>Endpoint info</button>
								</div>
							)}
						</dd>
					</div>
				))}
				{api.parameters.map((p) => (
					<div className="rr-dk-pp-fact" key={p.name}>
						<dt><code>{p.name}</code></dt>
						<dd>
							<div>{p.type}{p.description ? ` · ${p.description}` : ''}</div>
							{p.default && <div className="rr-dk-pp-quiet">Default {p.default}</div>}
						</dd>
					</div>
				))}
			</dl>
			<EndpointInfoModal
				endpointInfo={endpointRow ? publishedSourceEndpoint(endpointRow) : null}
				isOpen={endpointRow !== null}
				onClose={() => setEndpointRow(null)}
				onOpenLink={(url) => { window.open(url, '_blank', 'noopener'); }}
				displayName={endpointRow?.name}
				host={ConnectionManager.getInstance().getHttpUrl() || window.location.origin}
				tool={endpointTool}
				onOpenTool={openTool}
				onCreateEndpointKey={createEndpointKey}
				params={exampleParams}
				{...(endpointRow?.lanes ? { lanes: endpointRow.lanes } : {})}
			/>
		</section>
	);
}
