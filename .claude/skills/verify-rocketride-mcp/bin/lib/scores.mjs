// rrv scores: the local, preliminary retrieval scores (p08-local; plan section 8, "Retrieval
// scores"). Not a release gate: staging keeps the 10,000-pipe run. On the instance's SaaS engine
// alice publishes the seeded pipes with their READMEs (SDK deploy.add_pipe to @me) and the
// engine's serve-change trigger indexes them beside the function rows launch wrote. Each question
// then goes through the search tool over MCP as alice, and through the catalog command's own
// index call (py/scores_index.py), whose rows carry each list's rank: so keyword only, meaning
// only and the merge come from one search. The OSS engine gets the same pipes and questions
// through its search tool (self-hosted keyword search). Results go to PROOF_ROOT/p08-local/<sha>/.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { instancePaths, lockInstance } from './instance.mjs';
import { OSS_KEY, cleanEnv, engineOf, launch, searchPipes } from './launch.mjs';
import { cleanup } from './cleanup.mjs';
import { Transcript, connect, payload } from './mcp.mjs';
import { sleep } from './proc.mjs';
import { proofDirFor, redactTree, secretsOf } from './verify.mjs';
import { K, aggregate, scoreQuestion, unique } from '../scores/metrics.mjs';

const BIN = path.dirname(path.dirname(new URL(import.meta.url).pathname));
const PY = path.join(BIN, 'py');
const DATA = path.join(BIN, 'scores');
const VECTOR_NODE = 'rocketride_vector_1';
// Above the index's row count (120 functions and the seeded pipes), so the catalog command's
// index call returns every row of both lists with its ranks (the door reads 4 x limit per list).
const INDEX_LIMIT = 400;
// How deep the search tool's merge reads each list at `count: 10` (catalog_search reads 5 rows per
// hit; the door reads 4 x that per list). Longer lists would make the index orders differ from it.
const TOOL_DEPTH = 200;
const INDEX_WAIT_MS = 300000;
export const MODES = {
	keyword: 'keyword only (index)',
	meaning: 'meaning only (index)',
	hybrid: 'merged (index)',
	tool: 'merged (search tool)',
	selfHosted: 'self-hosted keyword (search tool)',
};

const log = (msg) => process.stderr.write(`rrv: ${msg}\n`);

// Runs a script on the worktree's engine Python with JSON on stdin; resolves its last stdout line as JSON.
function python(state, args, input, env = {}) {
	return new Promise((resolve, reject) => {
		const child = spawn(engineOf(state.worktree), args, { cwd: instancePaths(state.name).tmp, env: cleanEnv(env) });
		let out = '';
		let err = '';
		child.stdout.on('data', (d) => (out += d));
		child.stderr.on('data', (d) => (err += d));
		child.on('close', (code) => {
			try {
				resolve(JSON.parse(out.trim().split('\n').pop()));
			} catch {
				reject(new Error(`${path.basename(args[0])} exited ${code}: ${err.slice(-600)}`));
			}
		});
		child.stdin.end(input === undefined ? '' : JSON.stringify(input));
	});
}

// The labelled sets, read with the engine's PyYAML (the pinned Node tools have no YAML parser).
function loadData(state) {
	const files = { functions: path.join(DATA, 'functions.yaml'), pipes: path.join(DATA, 'pipes.yaml') };
	return python(state, ['-c', 'import json, sys, yaml; print(json.dumps({k: yaml.safe_load(open(v)) for k, v in json.load(sys.stdin).items()}))'], files);
}

// A stable project id per pipe key, so a rerun on a kept instance publishes a new version of the
// same pipe and its index row is replaced, not doubled.
export function projectIdOf(key) {
	const h = crypto.createHash('sha1').update(`rrv-p08:${key}`).digest('hex');
	return `${h.slice(0, 8)}-${h.slice(8, 12)}-5${h.slice(13, 16)}-${((parseInt(h[16], 16) & 3) | 8).toString(16)}${h.slice(17, 20)}-${h.slice(20, 32)}`;
}

function writePipe(dir, pipe) {
	const folder = path.join(dir, pipe.key);
	fs.mkdirSync(folder, { recursive: true });
	const definition = {
		name: pipe.name,
		description: pipe.description,
		schema: 2,
		source: 'webhook_1',
		project_id: projectIdOf(pipe.key),
		components: [
			{ id: 'webhook_1', provider: 'webhook', config: { hideForm: true, mode: 'Source', type: 'webhook' } },
			{ id: 'response_1', provider: 'response', config: { lanes: [] }, input: [{ lane: 'text', from: 'webhook_1' }] },
		],
		store: { version: '1.0.0', tagline: pipe.tagline, categories: ['pipeline'], tags: [], readme: './README.md', links: {}, mode: 'free', billing: { plans: [] } },
	};
	const file = path.join(folder, `${pipe.key}.pipe`);
	fs.writeFileSync(file, JSON.stringify(definition, null, 2));
	fs.writeFileSync(path.join(folder, 'README.md'), pipe.readme);
	return file;
}

// The result items: `f:<function>` and `p:<pipe key>`; a pipe not seeded by this run is `p?<address>`.
function itemOf(kind, name, keyOfProject) {
	if (kind === 'function') return `f:${name}`;
	const key = keyOfProject[String(name).split('.').slice(1).join('.')];
	return key ? `p:${key}` : `p?${name}`;
}

// The hits a cut search result still shows, in order: the server cuts a result over its size cap
// to a prefix of its JSON text, and a model reads only the hits in that prefix.
export function cutHits(text, keyOfProject) {
	return [...String(text).matchAll(/"kind": "(function|pipe)", "name": "([^"]+)"/g)].map((m) => itemOf(m[1], m[2], keyOfProject));
}

function rowItem(id, keyOfProject) {
	const [kind, rest] = [id.slice(0, id.indexOf(':')), id.slice(id.indexOf(':') + 1)];
	return itemOf(kind, kind === 'pipe' ? rest.split('|')[0] : rest, keyOfProject);
}

// The three orders of one search's rows: as merged, by keyword rank, by meaning rank.
export function ordersOf(rows, keyOfProject) {
	const by = (rank) => rows.filter((r) => r[rank] != null).sort((a, b) => a[rank] - b[rank]).map((r) => rowItem(r.id, keyOfProject));
	return { hybrid: unique(rows.map((r) => rowItem(r.id, keyOfProject))), keyword: unique(by('keywordRank')), meaning: unique(by('meaningRank')) };
}

const pct = (v) => (v == null ? '-' : `${(v * 100).toFixed(0)}%`);
const num = (v) => (v == null ? '-' : v.toFixed(2));

export function table(sets) {
	const lines = ['| Set | Mode | Questions | Hit@3 | Recall@10 | MRR@10 | nDCG@10 | No-answer empty |', '|---|---|---|---|---|---|---|---|'];
	for (const [set, modes] of Object.entries(sets))
		for (const [mode, a] of Object.entries(modes))
			lines.push(`| ${set} | ${MODES[mode]} | ${a.questions} (+${a.noAnswer} none) | ${pct(a.hit3)} | ${pct(a.recall10)} | ${num(a.mrr)} | ${num(a.ndcg10)} | ${pct(a.empty)} |`);
	return lines.join('\n');
}

export async function scores({ instance, worktree, keep }) {
	const unlock = lockInstance(instance);
	let proof;
	try {
		proof = proofDirFor('p08-local', worktree, instance);
	} catch (error) {
		unlock();
		throw error;
	}
	const t0 = Date.now();
	const timing = {};
	const lap = (name, since) => (timing[name] = Math.round((Date.now() - since) / 1000));
	const record = { meta: { sha: proof.sha, dirty: proof.dirty, instance, worktree, started: new Date().toISOString() }, errors: [] };
	let secrets = [];
	try {
		let t = Date.now();
		const state = await launch({ name: instance, worktree });
		lap('launch', t);
		secrets = secretsOf(instance);
		const fixtures = JSON.parse(fs.readFileSync(instancePaths(instance).fixtures, 'utf8'));
		const pipes = searchPipes(state, fixtures);
		if (!pipes) throw new Error('the SaaS source has no apps/mcp-search; set RRV_SAAS_DIR to a SaaS tree with the search pipelines');
		record.meta.saas = state.saas;
		const data = await loadData(state);
		const transcript = new Transcript(path.join(proof.dir, 'mcp.jsonl'));
		const saasUri = `http://127.0.0.1:${state.ports.saas}`;
		const ossUri = `http://127.0.0.1:${state.ports.oss}`;
		const sdk = async (uri, who, key, calls) => {
			transcript.write(who, 'sdk->', calls);
			const out = await python(state, [path.join(PY, 'sdk_call.py'), uri, key], calls);
			transcript.write(who, '<-sdk', out);
			return out;
		};

		// Seed: every pipe with its README, published as alice to @me on SaaS and with the OSS key on OSS.
		t = Date.now();
		const scratch = path.join(instancePaths(instance).tmp, 'p08-scores');
		const files = data.pipes.pipes.map((p) => writePipe(scratch, p));
		const keyOfProject = Object.fromEntries(data.pipes.pipes.map((p) => [projectIdOf(p.key), p.key]));
		const publish = (uri, who, key) => sdk(uri, who, key, files.map((file) => ({ method: 'deploy.add_pipe', args: [file], kwargs: { deploy_to: '@me', comment: 'rrv scores' } })));
		const [hosted, local] = await Promise.all([publish(saasUri, 'alice', fixtures.users.alice.key), publish(ossUri, 'oss', OSS_KEY)]);
		for (const [where, out] of [['SaaS', hosted], ['OSS', local]]) {
			const failed = out.filter((r) => !r.ok);
			if (failed.length) throw new Error(`${failed.length} of ${files.length} pipes failed to publish on ${where}: ${failed[0].error}`);
		}
		lap('publish', t);

		// Wait until the index holds each pipe's row with its README, as RocketRide reads it.
		t = Date.now();
		const audience = `=user/${fixtures.users.alice.userId}`;
		const address = (p) => `${fixtures.orgs.A.developerId}.${projectIdOf(p.key)}`;
		const wanted = data.pipes.pipes.map((p) => ({ id: `pipe:${address(p)}|${audience}`, text: p.readme.replace(/\r\n/g, '\n').trim() }));
		for (;;) {
			const got = await sdk(saasUri, 'rocketride', fixtures.users.rocketride.key, wanted.map((w) => ({ method: 'tool', kwargs: { tool: 'get', address: pipes.index, node_id: VECTOR_NODE, input: { object_id: w.id } } })));
			const stale = wanted.filter((w, i) => (got[i]?.result?.chunks ?? []).map((c) => c.content).join('\n') !== w.text);
			if (!stale.length) break;
			if (Date.now() - t > INDEX_WAIT_MS) throw new Error(`${stale.length} pipes are not indexed with their README after ${INDEX_WAIT_MS / 1000} s, e.g. ${stale[0].id}`);
			await sleep(3000);
		}
		lap('index', t);

		// Ask: every question through the index call (three orders) and through each engine's search tool.
		const questions = [
			...data.functions.questions.map((q) => ({ set: 'functions', ...q, answers: q.answers.map((a) => `f:${a}`), also: (q.also ?? []).map((a) => `f:${a}`) })),
			...data.pipes.questions.map((q) => ({ set: 'pipes', ...q, answers: q.answers.map((a) => `p:${a}`), also: (q.also ?? []).map((a) => `p:${a}`) })),
		];
		t = Date.now();
		transcript.write('rocketride', 'index->', { pipe: pipes.search, audiences: [audience, '@functions'], limit: INDEX_LIMIT, questions: questions.length });
		const indexed = await python(state, [path.join(PY, 'scores_index.py'), saasUri], { pipe: pipes.search, audiences: [audience, '@functions'], queries: questions.map((q) => q.q), limit: INDEX_LIMIT }, { RRV_KEY: fixtures.users.rocketride.key });
		transcript.write('rocketride', '<-index', indexed.map((r) => ({ query: r.query, rows: r.rows.length, top: r.rows.slice(0, K) })));
		if (indexed.some((r) => r.rows.length >= INDEX_LIMIT)) throw new Error(`a search returned ${INDEX_LIMIT} rows, so the lists may be cut; raise INDEX_LIMIT`);
		if (indexed.some((r) => r.rows.some((row) => row.keywordRank > TOOL_DEPTH || row.meaningRank > TOOL_DEPTH)))
			throw new Error(`a list ran past the ${TOOL_DEPTH} rows the search tool merges, so the index orders would not match it`);
		lap('index-queries', t);

		const truncated = { tool: 0, selfHosted: 0 };
		const ask = async (url, who, token, mode) => {
			const session = await connect({ url, token, caller: who, transcript });
			const out = [];
			try {
				for (const q of questions) {
					const result = await session.call('search', { query: q.q, count: K }, { timeout: 120000 });
					const body = payload(result);
					if (result.isError || !body?.ok) record.errors.push(`${MODES[mode]} search failed for "${q.q}": ${JSON.stringify(body).slice(0, 300)}`);
					out.push(body?.truncated ? cutHits(body.text, keyOfProject) : (body?.results ?? []).map((hit) => itemOf(hit.kind, hit.name, keyOfProject)));
					if (body?.truncated) truncated[mode]++;
				}
			} finally {
				await session.close();
			}
			return out;
		};
		t = Date.now();
		const viaTool = await ask(`${saasUri}/mcp`, 'alice', fixtures.users.alice.key, 'tool');
		lap('tool-queries', t);
		t = Date.now();
		const viaOss = await ask(`${ossUri}/mcp`, 'oss', OSS_KEY, 'selfHosted');
		lap('self-hosted-queries', t);

		// Score.
		const ranked = questions.map((q, i) => ({ ...ordersOf(indexed[i].rows, keyOfProject), tool: viaTool[i], selfHosted: viaOss[i] }));
		const perQuestion = questions.map((q, i) => ({
			set: q.set,
			q: q.q,
			answers: q.answers,
			also: q.also,
			modes: Object.fromEntries(
				Object.keys(MODES).map((mode) => [mode, { top: ranked[i][mode].slice(0, K), returned: ranked[i][mode].length, ...(q.answers.length ? scoreQuestion(ranked[i][mode], q.answers, q.also) : {}) }])
			),
		}));
		const sets = {};
		for (const set of ['functions', 'pipes'])
			sets[set] = Object.fromEntries(
				Object.keys(MODES).map((mode) => [mode, aggregate(questions.flatMap((q, i) => (q.set === set ? [{ answers: q.answers, also: q.also, ranked: ranked[i][mode] }] : [])))])
			);
		const foreign = unique(perQuestion.flatMap((r) => Object.values(r.modes).flatMap((m) => m.top.filter((item) => item.startsWith('p?')))));
		record.sets = sets;
		record.foreign = foreign;
		record.truncated = truncated;
		record.questions = perQuestion;
		record.counts = { functionQuestions: data.functions.questions.length, pipeQuestions: data.pipes.questions.length, pipes: data.pipes.pipes.length };
	} catch (error) {
		record.errors.push(error.message);
	} finally {
		timing.total = Math.round((Date.now() - t0) / 1000);
		record.meta.finished = new Date().toISOString();
		record.meta.seconds = timing;
		if (!keep) record.cleanup = await cleanup(instance);
		fs.writeFileSync(path.join(proof.dir, 'results.json'), JSON.stringify(record, null, 2));
		fs.writeFileSync(path.join(proof.dir, 'report.md'), report(record));
		redactTree(proof.dir, secrets);
		fs.rmSync(proof.lock, { recursive: true, force: true });
		unlock();
	}
	return { ok: record.errors.length === 0, proofDir: proof.dir, table: record.sets ? table(record.sets) : '', record };
}

function report(record) {
	const out = [`# Retrieval scores, local (p08-local)`, '', `Commit ${record.meta.sha}${record.meta.dirty ? ' (dirty)' : ''}, instance ${record.meta.instance}, ${record.meta.started}. Seconds: ${JSON.stringify(record.meta.seconds)}.`, ''];
	if (record.sets) out.push(table(record.sets), '');
	out.push(
		'Hit@3, recall@10, MRR@10 and nDCG@10 average the answerable questions; "No-answer empty" is the share of no-answer questions that got nothing back. `also` labels count only toward nDCG, at half gain.',
		'',
		'Index modes are one catalog-command index call per question (`py/scores_index.py`) within alice\'s `@me` and `@functions`, ordered by the merged score, the keyword rank or the meaning rank. The search tool modes are `search` with `count: 10` over MCP, as alice on SaaS and with the OSS key on the OSS engine.',
		''
	);
	if (record.truncated) out.push(`Search tool results cut at the server's size cap, so only the hits before the cut count: ${record.truncated.tool} hosted and ${record.truncated.selfHosted} self-hosted, of ${record.questions?.length ?? '?'} questions each.`, '');
	if (record.foreign?.length) out.push(`Pipes in results that this run did not seed (an instance kept from earlier runs?): ${record.foreign.join(', ')}`, '');
	if (record.errors.length) out.push('## Errors', '', ...record.errors.map((e) => `- ${e}`), '');
	if (record.questions) {
		out.push('## Misses', '', 'Answerable questions whose right answer is not in the top 3, per mode (rank of the first right answer, or - when not returned).', '');
		for (const r of record.questions.filter((r) => r.answers.length)) {
			const missed = Object.entries(r.modes).filter(([, m]) => !m.hit3);
			if (missed.length) out.push(`- [${r.set}] "${r.q}" (${r.answers.join(', ')}): ${missed.map(([mode, m]) => `${mode} ${m.rank ?? '-'}`).join(', ')}; merged top 3: ${r.modes.tool.top.slice(0, 3).join(', ')}`);
		}
		out.push('', '## No-answer questions', '');
		for (const r of record.questions.filter((r) => !r.answers.length)) out.push(`- [${r.set}] "${r.q}": ${Object.entries(r.modes).map(([mode, m]) => `${mode} ${m.returned}`).join(', ')} results; merged top 3: ${r.modes.tool.top.slice(0, 3).join(', ') || '(none)'}`);
		out.push('', 'Per-question lists are in `results.json` (`questions[].modes.<mode>.top`).');
	}
	return out.join('\n') + '\n';
}
