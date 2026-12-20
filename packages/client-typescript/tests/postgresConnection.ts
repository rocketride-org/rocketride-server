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
 * The keyring connection a live e2e suite's `db_postgres` node logs in with.
 *
 * The node holds no host, user or password: its service declares a `postgres`
 * credential, so a run is refused until a connection resolves for the node.
 * A suite adds a `postgres` connection with the test database's address and
 * login, chooses it for the node as the person's own choice (`use`) under the
 * key the pipeline's run reads it under (`<developerId>.<project_id>`), runs, then
 * deletes it, as the node test framework does for every node that declares a
 * credential (nodes/test/framework/runner.py).
 *
 * Environment (read when a suite runs with ROCKETRIDE_E2E=1):
 *   ROCKETRIDE_PG_HOST     - Postgres host (default: localhost)
 *   ROCKETRIDE_PG_PORT     - Postgres port (default: 5432)
 *   ROCKETRIDE_PG_USER     - Postgres username (default: postgres)
 *   ROCKETRIDE_PG_PASSWORD - Postgres password (required: the keyring takes no empty secret)
 *   ROCKETRIDE_PG_DATABASE - Postgres database name (default: postgres)
 */

import { randomUUID } from 'crypto';
import { RocketRideClient } from '../src/client';

/** The test database, from the environment. */
export const PG_CONFIG = {
	host: process.env.ROCKETRIDE_PG_HOST || 'localhost',
	port: parseInt(process.env.ROCKETRIDE_PG_PORT || '5432', 10),
	user: process.env.ROCKETRIDE_PG_USER || 'postgres',
	password: process.env.ROCKETRIDE_PG_PASSWORD || '',
	database: process.env.ROCKETRIDE_PG_DATABASE || 'postgres',
};

/**
 * Adds a `postgres` connection to the test database and chooses it for one node of a pipeline.
 *
 * The connection allows the write tier and the test database, which the node
 * names in its config.
 *
 * @param client - A connected client, signed in as the person the run is for.
 * @param projectId - The run's effective `project_id`: its run reads the person's choice under `<developerId>.<project_id>` (the signed-in organization's developer id). A run started with a `token` override takes the token as its `project_id`, so pass that same token here.
 * @param nodeId - The `db_postgres` component's id.
 * @param prefix - What the connection's name starts with, so a leftover is easy to find.
 * @returns The connection's id, for {@link removePostgresConnection}.
 * @throws Error when ROCKETRIDE_PG_PASSWORD is not set, or the error of a refused
 *   choice, after the connection it would have chosen is deleted.
 */
export async function addPostgresConnection(client: RocketRideClient, projectId: string, nodeId: string, prefix: string): Promise<string> {
	// Step 1: the connection; its password is a secret field, which may not be empty
	if (!PG_CONFIG.password) {
		throw new Error('Set ROCKETRIDE_PG_PASSWORD: the db_postgres node logs in with a keyring connection, whose password may not be empty');
	}
	const created = await client.credentials.create({
		type: 'postgres',
		scope: 'user',
		name: `${prefix}-${randomUUID().slice(0, 12)}`,
		fields: { host: PG_CONFIG.host, port: PG_CONFIG.port, user: PG_CONFIG.user, scopes: ['write', PG_CONFIG.database] },
		secretFields: { password: PG_CONFIG.password },
	});

	// Step 2: chosen for the node as the person's own choice for this use, so an
	// older postgres connection of theirs (their default) is not the one used; a
	// refused choice deletes the connection, since the caller never receives its
	// id to remove it
	try {
		await client.credentials.use(`${client.getAccountInfo()?.organization?.developerId ?? ''}.${projectId}`, nodeId, created.id);
	} catch (error) {
		await removePostgresConnection(client, created.id);
		throw error;
	}
	return created.id;
}

/**
 * Deletes a connection {@link addPostgresConnection} added, and every choice of it; best effort.
 *
 * @param client - The client that added it.
 * @param connectionId - Its id, or undefined when none was added.
 */
export async function removePostgresConnection(client: RocketRideClient, connectionId: string | undefined): Promise<void> {
	if (!connectionId) return;
	try {
		await client.credentials.delete(connectionId);
	} catch {
		// Best-effort cleanup
	}
}
