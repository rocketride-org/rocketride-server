// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MONACO LANGUAGES - the language id a file's name or extension selects
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { detectLanguage } from './languages';

// ==== Tests ==================================================================

test('names whose last extension says nothing are found by the whole name', () => {
	assert.equal(detectLanguage('Dockerfile'), 'dockerfile');
	assert.equal(detectLanguage('src/Makefile'), 'makefile');
	assert.equal(detectLanguage('.env.local'), 'ini');
	assert.equal(detectLanguage('CMakeLists.txt'), 'cmake');
});

test('an unknown name falls back to plaintext', () => {
	assert.equal(detectLanguage('notes.unknownext'), 'plaintext');
	assert.equal(detectLanguage('LICENSE'), 'plaintext');
});
