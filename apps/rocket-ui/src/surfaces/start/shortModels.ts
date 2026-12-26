// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import type { ModelChoice } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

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
 */
export function shortModels(setup: Pick<ModelSetup, 'ready'>, asked: ModelChoice | undefined): ShortModel[] {
	return setup.ready.flatMap((provider) => {
		const listed = provider.models.kind === 'listed' ? provider.models : undefined;
		const own = asked?.provider === provider.id ? asked.model : undefined;
		const names = [own, listed?.default].filter((name, at, all): name is string => !!name && all.indexOf(name) === at);
		return names.map((model) => ({
			choice: { provider: provider.id, model },
			title: [...(listed?.offers ?? []), ...(listed?.retired ?? [])].find((offer) => offer.model === model)?.title ?? model,
			provider: provider.title,
			current: model === own,
		}));
	});
}
