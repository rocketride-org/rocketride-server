/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Task lifecycle commands: start, stop, upload, list.
 *
 * All output is plain, line-oriented, append-only text (or `--json`) —
 * continuous monitoring belongs to the platform's monitor apps, not the
 * CLI.
 */

import { randomUUID } from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import * as glob from 'glob';
import { Command } from 'commander';
import { DAPMessage, UPLOAD_RESULT } from '../../client/types';
import { guessMimeType } from '../../client/mime';
import { addConnectionOptions, connectClient, envOption, loadPipelineConfig, runCliCommand, formatSize, parsePositiveCount } from '../common';

/**
 * glob options for every lookup below. On Windows the backslash is the
 * path separator, which glob otherwise reads as an escape and then
 * matches nothing (validate.ts does the same).
 */
const GLOB_OPTIONS = { nodir: true, windowsPathsNoEscape: process.platform === 'win32' };

/** What the file arguments of `upload` came to. */
export interface FoundFiles {
	/** Absolute paths of every matched file, each once. */
	files: string[];
	/** The arguments that name no file: no such path, and a pattern that matches no file. */
	unmatched: string[];
	/** Hidden files and folders (names starting with '.') the folder walks left out. */
	hiddenSkipped: number;
	/** Folders the walks could not list (no permission, gone mid-walk) and so left out. */
	unreadableFolders: number;
}

/**
 * Collect the files under a folder, leaving out hidden entries and folders it cannot read.
 *
 * An entry whose name starts with '.' (a file, or a folder such as `.git`
 * with everything in it) is counted and not entered: a hidden file is
 * uploaded only when the command line names it. A folder that cannot be
 * listed (a root-owned `lost+found`) is counted and skipped, so one
 * unreadable corner does not cost the upload every other file. A linked
 * folder is not followed, so a link loop cannot recurse.
 *
 * @param folder - The folder to walk.
 * @param files - Receives the absolute path of every file found.
 * @param counts - Its `hiddenSkipped` and `unreadableFolders` counts are raised.
 */
function walkFolder(folder: string, files: string[], counts: Pick<FoundFiles, 'hiddenSkipped' | 'unreadableFolders'>): void {
	// step: list the folder whole before entering anything, so a read error leaves no half-listed folder
	let entries: fs.Dirent[];
	try {
		entries = fs.readdirSync(folder, { withFileTypes: true });
	} catch {
		counts.unreadableFolders++;
		return;
	}
	for (const entry of entries) {
		const fullPath = path.join(folder, entry.name);
		if (entry.name.startsWith('.')) {
			// A hidden entry is counted, never entered
			counts.hiddenSkipped++;
		} else if (entry.isDirectory()) {
			walkFolder(fullPath, files, counts);
		} else if (entry.isFile() || (entry.isSymbolicLink() && statOrUndefined(fullPath)?.isFile())) {
			// A file, or a link that leads to one; a link the system cannot follow is left out
			files.push(fullPath);
		}
	}
}

/**
 * Stat a path, answering undefined when the system cannot say what it is.
 *
 * `throwIfNoEntry: false` covers only a missing path: a link that leads back
 * to itself (ELOOP) or a path with no permission on the way to it still
 * throws, and one such entry must not cost the upload every other file.
 *
 * @param file - The path to stat (links are followed).
 * @returns Its stats, or undefined when it is missing or cannot be read.
 */
function statOrUndefined(file: string): fs.Stats | undefined {
	try {
		return fs.statSync(file, { throwIfNoEntry: false });
	} catch {
		return undefined;
	}
}

/**
 * Expand file arguments (files, folders, glob patterns) into a
 * de-duplicated list of absolute file paths.
 *
 * A file is taken as named, hidden or not. A folder is walked with its
 * hidden entries, and the folders it cannot read, left out and counted.
 * Anything else is a glob pattern, which (as in a shell) matches a hidden
 * name only when the pattern spells the leading dot. An argument that comes
 * to no file at all is reported in `unmatched`, so the caller can refuse it
 * rather than drop it.
 *
 * @param patterns - CLI file arguments.
 * @returns The matched files, the arguments that matched none, and the hidden and unreadable-folder counts.
 */
export function findFiles(patterns: string[]): FoundFiles {
	const files: string[] = [];
	const unmatched: string[] = [];
	const counts = { hiddenSkipped: 0, unreadableFolders: 0 };
	for (const pattern of patterns) {
		const fullPath = path.resolve(pattern);
		// step: ask what the argument names; one the system cannot say that about (a link that leads
		// back to itself, no permission on the way to it) names no file and is reported so
		let stat: fs.Stats | undefined;
		try {
			stat = fs.statSync(fullPath, { throwIfNoEntry: false });
		} catch {
			unmatched.push(pattern);
			continue;
		}
		if (stat?.isFile()) {
			files.push(fullPath);
		} else if (stat?.isDirectory()) {
			walkFolder(fullPath, files, counts);
		} else {
			// Not a file or folder: a glob pattern, which must match at least one file
			const matches = glob.sync(pattern, GLOB_OPTIONS);
			if (matches.length === 0) {
				unmatched.push(pattern);
			}
			files.push(...matches.map((f) => path.resolve(f)));
		}
	}
	return { files: [...new Set(files)], unmatched, ...counts };
}

/**
 * Split a file list into readable files and per-file error strings.
 *
 * @param filesList - Absolute paths to validate.
 * @returns Tuple of [valid paths, error messages].
 */
function validateFiles(filesList: string[]): [string[], string[]] {
	const validFiles: string[] = [];
	const invalidFiles: string[] = [];
	for (const filepath of filesList) {
		try {
			if (fs.existsSync(filepath) && fs.statSync(filepath).isFile()) {
				// Open/close to surface permission problems before upload
				const fd = fs.openSync(filepath, 'r');
				fs.closeSync(fd);
				validFiles.push(filepath);
			} else {
				invalidFiles.push(`File not found: ${path.basename(filepath)}`);
			}
		} catch (error) {
			invalidFiles.push(`Cannot read ${path.basename(filepath)}: ${error}`);
		}
	}
	return [validFiles, invalidFiles];
}

/**
 * Register the task lifecycle commands on the program.
 *
 * @param program - The root commander program.
 */
export function registerTaskCommands(program: Command): void {
	// ── start ────────────────────────────────────────────────────────────
	const startCmd = program
		.command('start')
		.description('Start a new pipeline')
		.addOption(envOption('--pipeline <file>', 'Path to pipeline configuration file (can use ROCKETRIDE_PIPELINE in .env or env var)', 'ROCKETRIDE_PIPELINE'))
		.option('--token <token>', "Override the pipeline-id segment of the run's address (the pipeline's project_id): the run is addressed developerId.<token>.source; not a credential")
		.option('--threads <num>', 'Number of threads to use for pipeline execution (default: server policy)', parsePositiveCount)
		.option('--args <args...>', 'Additional arguments to pass to pipeline execution')
		.action(async (options) => {
			// The pipeline file is the local input a --json=FILE must not name
			await runCliCommand(options, [options.pipeline], async (out) => {
				if (!options.pipeline) {
					return out.fail('Pipeline file is required for the start command', 'pass --pipeline or set ROCKETRIDE_PIPELINE in .env');
				}
				const pipelineData = loadPipelineConfig(options.pipeline);
				out.line(`Starting pipeline from ${options.pipeline}...`);
				const client = await connectClient(options);
				const result = await client.use({
					pipeline: pipelineData,
					threads: options.threads,
					token: options.token,
					args: options.args || [],
				});
				const token = result.token;
				out.line('Pipeline started.');
				out.line(`Token: ${token}`);
				out.line(`Stop it with: rocketride stop --token ${token}`);
				out.result({ token });
				return 0;
			});
		});
	addConnectionOptions(startCmd);

	// ── stop ─────────────────────────────────────────────────────────────
	const stopCmd = program
		.command('stop')
		.description('Stop a running task')
		.addOption(envOption('--token <token>', 'Task token to stop (can use ROCKETRIDE_TOKEN in .env or env var)', 'ROCKETRIDE_TOKEN'))
		.action(async (options) => {
			await runCliCommand(options, async (out) => {
				if (!options.token) {
					return out.fail('Token is required for the stop command', 'pass --token or set ROCKETRIDE_TOKEN in .env');
				}
				const client = await connectClient(options);
				await client.terminate(options.token);
				out.line(`Task ${options.token} terminated.`);
				out.result({ token: options.token, terminated: true });
				return 0;
			});
		});
	addConnectionOptions(stopCmd);

	// ── list ─────────────────────────────────────────────────────────────
	const listCmd = program
		.command('list')
		.description('List all active tasks')
		.action(async (options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectClient(options);
				const tasks = await client.getTasks();
				if (tasks.length === 0) {
					out.line('No active tasks found');
				} else {
					out.line(`Found ${tasks.length} active task(s):`);
					out.line('');
					tasks.forEach((task, i) => {
						out.line(`Task ${i + 1}:`);
						out.line(`  Name: ${String(task.name ?? 'N/A')}`);
						out.line(`  Token: ${String(task.token ?? 'N/A')}`);
						out.line(`  Source: ${String(task.source ?? 'N/A')}`);
						out.line(`  Status: ${String(task.status ?? 'N/A')}`);
						const description = String(task.description ?? '');
						if (description && description !== 'N/A') {
							out.line(`  Description: ${description}`);
						}
						out.line('');
					});
				}
				out.result({ tasks });
				return 0;
			});
		});
	addConnectionOptions(listCmd);

	// ── upload ───────────────────────────────────────────────────────────
	const uploadCmd = program
		.command('upload')
		.description('Upload files using --pipeline or an existing task token')
		.argument('<files...>', 'Files, wildcards, or directories to upload')
		.addOption(envOption('--pipeline <file>', 'Pipeline file to start new task (can use ROCKETRIDE_PIPELINE in .env or env var)', 'ROCKETRIDE_PIPELINE'))
		.addOption(envOption('--token <token>', 'Existing task token to use for uploads (can use ROCKETRIDE_TOKEN in .env or env var)', 'ROCKETRIDE_TOKEN'))
		.option('--threads <num>', 'Number of threads to use for pipeline execution (default: server policy)', parsePositiveCount)
		.option('--max-concurrent <num>', 'Maximum number of concurrent file uploads', parsePositiveCount, 5)
		.option('--args <args...>', 'Additional arguments to pass to pipeline execution')
		.action(async (files, options, command: Command) => {
			// Resolve --pipeline vs --token: an explicit CLI flag overrides the other
			// option's environment default; passing both on the CLI is refused.
			const pipelineFromCli = command.getOptionValueSource('pipeline') === 'cli';
			const tokenFromCli = command.getOptionValueSource('token') === 'cli';
			const effectivePipeline: string | undefined = tokenFromCli && !pipelineFromCli ? undefined : options.pipeline;
			const effectiveToken: string | undefined = pipelineFromCli && !tokenFromCli ? undefined : options.token;

			// step: expand the file arguments (files, folders, patterns) once, before the output channel
			// exists: the files found are the inputs a --json=FILE must not name, and the same list is
			// what the body uploads. An error is kept for the body, which reports it as any other failure.
			let found: FoundFiles = { files: [], unmatched: [], hiddenSkipped: 0, unreadableFolders: 0 };
			let findError: unknown;
			try {
				found = findFiles(files);
			} catch (error) {
				findError = error ?? new Error('the files to upload could not be listed');
			}
			// The pipeline file and the files to upload are the local inputs a --json=FILE must not name: the
			// arguments as typed first (so a refusal names a file as it was typed), then every file a folder
			// or pattern came to
			const protectedPipeline = effectivePipeline && (pipelineFromCli || !effectiveToken) ? effectivePipeline : undefined;
			await runCliCommand(options, [protectedPipeline, ...files, ...found.files], async (out) => {
				if (pipelineFromCli && tokenFromCli) {
					return out.fail('Cannot specify both --pipeline and --token for the upload command', 'pass --pipeline to start a fresh run, or --token to upload to an existing task');
				}
				if (!effectivePipeline && !effectiveToken) {
					return out.fail('Either --pipeline or --token must be specified for the upload command', 'pass one of them or set ROCKETRIDE_PIPELINE/ROCKETRIDE_TOKEN in .env');
				}
				const maxConcurrent: number = options.maxConcurrent;

				// step: an argument that names no file stops the command before anything is sent
				if (findError !== undefined) throw findError;
				if (found.unmatched.length > 0) {
					return out.fail(`No files found matching ${found.unmatched.join(', ')}`, 'nothing was uploaded');
				}
				// step: say how many hidden entries and unreadable folders the folder walks left out, in one
				// line, so none goes missing unsaid
				const notes: string[] = [];
				if (found.hiddenSkipped > 0) {
					notes.push(`left out ${found.hiddenSkipped} hidden file(s) or folder(s) (names starting with '.') under the folders named; name a hidden file to upload it`);
				}
				if (found.unreadableFolders > 0) {
					notes.push(`${found.unreadableFolders} folder(s) could not be read and were left out`);
				}
				if (notes.length > 0) {
					out.warn(notes.join('; '));
				}

				// step: validate the files found
				const allFiles = found.files;
				if (allFiles.length === 0) {
					return out.fail('No files found matching the specified patterns');
				}
				const [validFiles, invalidFiles] = validateFiles(allFiles);
				for (const error of invalidFiles) {
					out.line(`skipped  ${error}`);
				}
				if (validFiles.length === 0) {
					return out.fail('No valid files found');
				}
				out.line(`Uploading ${validFiles.length} file(s)...`);

				// step: per-file progress lines from upload events (append-only)
				const onEvent = async (message: DAPMessage): Promise<void> => {
					if ((message.event || '') !== 'apaevt_status_upload') return;
					const body = (message.body || {}) as Record<string, unknown>;
					const action = String(body.action || '');
					const name = path.basename(String(body.filepath || 'unknown'));
					if (action === 'complete') {
						out.line(`uploaded ${name} (${formatSize(Number(body.file_size) || 0)})`);
					} else if (action === 'error') {
						out.line(`failed   ${name}: ${String(body.error || 'Unknown error')}`);
					}
				};
				const client = await connectClient(options, onEvent);

				// step: resolve the task token (start a pipeline when asked to)
				let taskToken: string | undefined = effectiveToken;
				const managePipeline = Boolean(effectivePipeline) && !effectiveToken;
				let createdControl = false;
				let mintedUploadToken = false;
				if (managePipeline) {
					const pipelineConfig = loadPipelineConfig(effectivePipeline!);
					// Keep the pipeline's own project_id so chosen Agent Connections (dev:<project_id>)
					// resolve; only mint an upload-<uuid> id when an object pipeline omits project_id.
					const hasObjectConfig = typeof pipelineConfig === 'object' && pipelineConfig !== null && !Array.isArray(pipelineConfig);
					mintedUploadToken = hasObjectConfig && !pipelineConfig.project_id;
					const useResult = await client.use({
						pipeline: pipelineConfig,
						threads: options.threads,
						...(mintedUploadToken ? { token: `upload-${randomUUID()}` } : {}),
						args: options.args || [],
					});
					taskToken = useResult.token;
					createdControl = useResult.converged !== 'none';
					// The private address, so a caller can follow or stop this run
					out.line(`Token: ${taskToken}`);
				}

				// step: send the files and collect per-file results
				const startTime = Date.now();
				let results: UPLOAD_RESULT[];
				try {
					const fileObjects = await Promise.all(
						validFiles.map(async (filePath) => {
							const stats = fs.statSync(filePath);
							// Prefer a disk-backed Blob so large files stream in 1 MiB chunks without loading into RAM
							const part: BlobPart = typeof fs.openAsBlob === 'function' ? await fs.openAsBlob(filePath, { type: guessMimeType(filePath) }) : fs.readFileSync(filePath);
							return {
								file: new File([part], path.basename(filePath), {
									type: guessMimeType(filePath),
									lastModified: stats.mtimeMs,
								}),
								objinfo: { filepath: filePath, size: stats.size },
							};
						})
					);
					results = await client.sendFiles(fileObjects, taskToken!, maxConcurrent);
				} finally {
					// step: in a finally so a failed read or send never strands it, clean up
					// a private upload-<uuid> control directly, or release this command's
					// attachment to a shared project_id control so overlapping uploads never
					// terminate each other's unfinished transfers
					if (managePipeline && taskToken) {
						try {
							if (mintedUploadToken && createdControl) {
								await client.terminate(taskToken);
							} else if (!mintedUploadToken && typeof client.buildRequest === 'function' && typeof client.request === 'function') {
								const releaseResp = await client.request(
									client.buildRequest('rrext_release_task', {
										token: taskToken,
										arguments: { created: createdControl },
									})
								);
								if (releaseResp && releaseResp.success === false) {
									out.warn(`failed to release upload pipeline: ${releaseResp.message || 'server refused rrext_release_task'}`);
								}
							}
						} catch (error) {
							out.warn(`failed to release upload pipeline: ${error}`);
						}
					}
				}
				const elapsedSeconds = (Date.now() - startTime) / 1000;

				// step: summarize
				const succeeded = results.filter((r) => r.action === 'complete');
				const failed = results.filter((r) => r.action !== 'complete');
				const totalBytes = succeeded.reduce((sum, r) => sum + (r.file_size || 0), 0);
				out.line('');
				out.line(`Uploaded ${succeeded.length} of ${results.length} file(s), ${formatSize(totalBytes)} in ${elapsedSeconds.toFixed(1)}s.`);
				if (failed.length > 0) {
					out.line(`Failed: ${failed.length} file(s).`);
				}
				out.result({
					uploaded: succeeded.length,
					failed: failed.length,
					totalBytes,
					elapsedSeconds,
					files: results.map((r) => ({
						filepath: r.filepath,
						action: r.action,
						size: r.file_size,
						...(r.error ? { error: r.error } : {}),
					})),
					...(invalidFiles.length > 0 ? { skipped: invalidFiles } : {}),
				});
				return failed.length > 0 ? 1 : 0;
			});
		});
	addConnectionOptions(uploadCmd);
}
