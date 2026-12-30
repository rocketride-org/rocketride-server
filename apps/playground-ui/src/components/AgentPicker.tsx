// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AgentPicker — no agent yet (a first run, or Choose an agent): the shared
 * pipe picker (C.16c) in the conversation's place. A tile's Open opens that
 * agent at once, and the Playground picks its way in (`pickSource`), so
 * there is no source step (W4). Simple titles it "Choose an agent";
 * Advanced keeps the developer words. In the browser app a person with no
 * published agent gets a way to the builder; the dev tool, which is already
 * beside it, keeps the picker's own empty answer.
 */

import React, { type CSSProperties } from 'react';
import { Button, ConnectionManager, EmptyState } from 'shell';
import { PipePicker } from 'shared/components/pipe-picker';
import type { IPipeChoice } from 'shared/components/pipe-picker';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	landing: {
		flex: 1,
		minHeight: 0,
		overflowY: 'auto',
		padding: 32,
		boxSizing: 'border-box',
	} as CSSProperties,
};

// =============================================================================
// EMPTY STATE
// =============================================================================

/** The builder app's id (rocket-ui's APP_ID). */
const BUILDER_APP_ID = 'rocketride.pipeBuilder';

const NO_AGENTS = (
	<EmptyState
		title="No agents yet"
		description="Build one, publish it, and it shows up here."
		action={
			<Button variant="primary" onClick={() => ConnectionManager.getInstance().emit('shell:switchApp', { appId: BUILDER_APP_ID })}>
				Build an agent
			</Button>
		}
	/>
);

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link AgentPicker}. */
export interface IAgentPickerProps {
	/** Simple view. */
	simple: boolean;
	/** Whether the choice is written into the page URL (the browser app). */
	writeLink: boolean;
	/** Fired with the chosen address (a pipe's; the Playground picks its way in) and its name. */
	onChoose: (address: string, name: string) => void;
}

/**
 * Renders the picker.
 *
 * @param props - {@link IAgentPickerProps}.
 * @returns The picker.
 */
export const AgentPicker: React.FC<IAgentPickerProps> = ({ simple, writeLink, onChoose }) => (
	<div style={styles.landing}>
		<PipePicker interfaceType="source" interfaceLabel={simple ? 'way in' : 'source'} title={simple ? 'Choose an agent' : 'Choose a pipeline'} subtitle={simple ? 'Agents shared with you, your teams and your organization. Search to find more in the store.' : 'Pipelines published to you, your teams and your organization, or search the store. To try your own Play run, enter its address.'} chooseLabel="Open" writeLink={writeLink} emptyOwn={writeLink ? NO_AGENTS : undefined} onChoosePipe={(pipe) => onChoose(pipe.address, pipe.name)} onChoose={(choice: IPipeChoice) => onChoose(choice.address, choice.pipeName)} />
	</div>
);
