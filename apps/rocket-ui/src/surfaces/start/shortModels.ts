// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { builderProviders } from 'shared/modules/agent/connectModel';
import type { ModelChoice } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import type { ModelAllowed } from './readiness';

/** One model of the start screen's menu. */
export interface ShortModel {
	readonly choice: ModelChoice;
	readonly title: string;
	readonly provider: string;
	/** The model a first turn asks. */
	readonly current: boolean;
}

/**
 * The start screen's short model list: the default of each provider that can answer now, as its node names it,
 * with the model a first turn asks in its provider's place in the list when it is not that default. A provider
 * that takes typed names has no default, so it shows only while one of its models is asked.
 * Only the providers Builder mode offers are listed (builderProviders), the asked one always among them.
 * A listed model its connection does not allow is left out.
 */
export function shortModels(setup: Pick<ModelSetup, 'ready'>, asked: ModelChoice | undefined, modelAllowed: ModelAllowed = () => true): ShortModel[] {
	return builderProviders(setup.ready, asked?.provider).flatMap((provider) => {
		const listed = provider.models.kind === 'listed' ? provider.models : undefined;
		const own = asked?.provider === provider.id ? asked.model : undefined;
		const names = [own, listed?.default].filter((name, at, all): name is string => !!name && all.indexOf(name) === at && (!listed || modelAllowed(provider, name)));
		return names.map((model) => ({
			choice: { provider: provider.id, model },
			title: [...(listed?.offers ?? []), ...(listed?.retired ?? [])].find((offer) => offer.model === model)?.title ?? model,
			provider: provider.title,
			current: model === own,
		}));
	});
}
