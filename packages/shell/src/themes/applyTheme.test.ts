// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for applyTheme. Run via `./builder shell:test`. */

import assert from 'node:assert/strict';
import { after, it } from 'node:test';

import { installFakeDom } from '../util/testDom';
import { applyTheme } from './applyTheme';
import type { ThemeTokens } from './tokens';

const page = installFakeDom();
after(() => page.uninstall());

it('a token only the previous theme sets leaves :root with it; other inline styles stay', () => {
	const { style } = page.document.documentElement;
	style.setProperty('--app-own', '1px');
	applyTheme({ '--rr-bg-paper': 'white', '--rr-bg-rail-active': 'silver' } as unknown as ThemeTokens);
	applyTheme({ '--rr-bg-paper': 'black' } as unknown as ThemeTokens);
	assert.deepEqual([style['--rr-bg-paper'], style['--rr-bg-rail-active'], style['--app-own']], ['black', undefined, '1px']);
});
