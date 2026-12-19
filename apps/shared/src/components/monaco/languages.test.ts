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

test('a dotfile reads the same whether found by name or by extension', () => {
	// Single-dot dotfiles live in the extension table only; .gitignore used to be plaintext there and ini by name
	for (const name of ['.gitignore', '.dockerignore', '.editorconfig', '.env']) {
		assert.equal(detectLanguage(name), 'ini', name);
		assert.equal(detectLanguage(`project/${name}`), 'ini', `project/${name}`);
	}
	assert.equal(detectLanguage('templates/Node.gitignore'), 'ini');
});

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
