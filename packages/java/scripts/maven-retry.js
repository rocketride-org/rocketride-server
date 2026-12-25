// MIT License -- see LICENSE in the repository root.
const { setTimeout: delay } = require('node:timers/promises');

/** Retry Maven repository resolution failures, never compilation or test failures. */
async function withMavenRetry(run, { task, sleep = delay } = {}) {
	for (let attempt = 0; ; attempt++) {
		let resolutionFailed = false;
		let buildFailed = false;
		let tail = '';
		const onOutput = (chunk) => {
			// Keep enough context across chunks, without retaining the whole build log.
			const output = tail + chunk;
			resolutionFailed ||= /Could not transfer (?:artifact|metadata)|No plugin found for prefix 'dependency'/i.test(output);
			resolutionFailed ||= /was cached in the local repository, resolution will not be reattempted/i.test(output);
			buildFailed ||= /^\[ERROR\][^\r\n]*(?:COMPILATION ERROR|There are test failures)/im.test(output);
			tail = output.slice(-16384);
		};
		try {
			// Maven caches failed downloads. Force a fresh resolution on retries.
			return await run(attempt ? ['-U'] : [], onOutput);
		} catch (error) {
			const message = error.message || '';
			buildFailed ||= /^(?:COMPILATION ERROR|There are test failures)/i.test(message);
			onOutput(message);
			if (buildFailed || !resolutionFailed || attempt === 2) throw error;
			const waitMs = 1000 * (attempt + 1);
			if (task) {
				task.output = `Maven repository resolution failed; retrying in ${waitMs / 1000}s (${attempt + 1}/2)`;
			}
			await sleep(waitMs);
		}
	}
}

module.exports = { withMavenRetry };
