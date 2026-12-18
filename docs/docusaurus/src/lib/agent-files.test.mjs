// Checks the hand-written agent files served from static-agent-files/.
// Agent skills discovery 0.2.0 clients must reject a skill whose sha256 does
// not match the index digest, so an edit to SKILL.md without a digest update
// breaks installs. Run with the other docs unit tests (docs:unit).
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'static-agent-files');

async function readJson(rel) {
	return JSON.parse(await readFile(path.join(ROOT, rel), 'utf8'));
}

function frontMatter(text) {
	const match = /^---\n([\s\S]*?)\n---\n/.exec(text);
	assert.ok(match, 'SKILL.md starts with front matter');
	const fields = {};
	for (const line of match[1].split('\n')) {
		const at = line.indexOf(': ');
		fields[line.slice(0, at)] = line.slice(at + 2);
	}
	return fields;
}

describe('agent skills index', () => {
	it('lists each served skill with the digest, name and description of its SKILL.md', async () => {
		const index = await readJson('.well-known/agent-skills/index.json');
		assert.equal(index.$schema, 'https://schemas.agentskills.io/discovery/0.2.0/schema.json');
		assert.ok(index.skills.length > 0);
		for (const skill of index.skills) {
			assert.equal(skill.type, 'skill-md');
			assert.ok(skill.url.startsWith('/'), `${skill.name}: url is a site path`);
			const bytes = await readFile(path.join(ROOT, skill.url));
			const digest = `sha256:${createHash('sha256').update(bytes).digest('hex')}`;
			assert.equal(skill.digest, digest, `${skill.name}: update the digest in index.json`);
			const fields = frontMatter(bytes.toString('utf8'));
			assert.equal(fields.name, skill.name);
			assert.equal(fields.description, skill.description);
		}
	});
});

describe('MCP server card', () => {
	it('points at the hosted MCP server', async () => {
		const card = await readJson('.well-known/mcp/server-card.json');
		assert.equal(card.remotes[0].url, 'https://api.rocketride.ai/mcp');
		const serverJson = JSON.parse(await readFile(path.join(ROOT, '..', '..', '..', 'server.json'), 'utf8'));
		assert.equal(card.version, serverJson.version, 'keep the card version in step with server.json');
		for (const field of ['$schema', 'name', 'title', 'description', 'websiteUrl', 'repository']) {
			assert.deepEqual(card[field], serverJson[field], `keep the card ${field} in step with server.json`);
		}
		assert.deepEqual(card.remotes, serverJson.remotes, 'keep the card remotes in step with server.json');
	});
});
