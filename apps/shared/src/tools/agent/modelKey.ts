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

// =============================================================================
// MODEL KEY — which providers the key card offers, and which one it starts on
// =============================================================================

import { DEFAULT_PROVIDER, type ProviderOffer } from '../../modules/agent/model';

/**
 * The providers the key card offers as buttons: one per connection type, since one key serves every
 * node of its type, taken from the engine's catalogue as the model menu reads it. The default
 * provider's comes first, the rest in the menu's order. The provider the conversation asked
 * stands for its type, so the card can start on it.
 *
 * @param offers - Every provider, as the model menu reads them.
 * @param service - The chat node of the provider the conversation asked, if any.
 * @returns The providers, one per type.
 */
export function keyProviders(offers: readonly ProviderOffer[], service?: string): ProviderOffer[] {
	const ordered = [...offers.filter((offer) => offer.id === DEFAULT_PROVIDER), ...offers.filter((offer) => offer.id !== DEFAULT_PROVIDER)];
	const asked = ordered.find((offer) => offer.service === service);
	return ordered.filter((offer, index) => (asked && offer.credentialType === asked.credentialType ? offer === asked : ordered.findIndex((first) => first.credentialType === offer.credentialType) === index));
}

/**
 * The provider the key card starts on: the one the conversation asked (by its chat node), else the
 * default provider, else the first.
 *
 * @param providers - The card's providers.
 * @param service - The chat node of the provider the conversation asked, if any.
 * @returns The provider, or undefined when there is none.
 */
export function startingProvider(providers: readonly ProviderOffer[], service?: string): ProviderOffer | undefined {
	return providers.find((offer) => offer.service === service) ?? providers.find((offer) => offer.id === DEFAULT_PROVIDER) ?? providers[0];
}
