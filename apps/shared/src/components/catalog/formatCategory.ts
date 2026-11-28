// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Stored categories whose label is not their word capitalised. `pipeline`
 * reads "Agents": the product calls a published pipeline an agent wherever a
 * person reads it, while the stored value, filter keys and API values keep
 * the word `pipeline`.
 */
const CATEGORY_LABELS: Record<string, string> = {
	ai: 'AI',
	pipeline: 'Agents',
};

/**
 * The label a person reads for a stored catalog category. Only the label
 * changes: callers keep the stored value as their key.
 *
 * @param cat - The category as stored in the manifest (e.g. "tools", "pipeline").
 * @returns The display label (e.g. "Tools", "Agents").
 */
export const formatCategory = (cat: string): string => {
	// Manifests write a category in any case, so the lookup ignores case
	const key = cat.toLowerCase();
	// Own labels only: a category named `constructor` or `__proto__` reads as any other word
	if (Object.hasOwn(CATEGORY_LABELS, key)) return CATEGORY_LABELS[key];
	// Any other category reads as its stored word with a capital first letter
	return cat.charAt(0).toUpperCase() + cat.slice(1);
};
