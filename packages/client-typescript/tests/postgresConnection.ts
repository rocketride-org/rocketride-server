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
 * credential, so a run is refused until the node names a connection the
 * caller has. A suite adds a `postgres` connection of its own, with a name of
 * its own, holding the test database's address and login; its pipeline's node
 * names it (`"connection": "<name>"`); the suite runs, then deletes it.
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

/** A connection {@link addPostgresConnection} added: its id, to delete it, and its name, for the node's config. */
export interface PostgresConnection {
	id: string;
	name: string;
}

/**
 * Adds a `postgres` connection of the caller's own to the test database, under a name of its own.
 *
 * The connection may write and allows the test database, which the node names
 * in its config beside the connection's name.
 *
 * @param client - A connected client, signed in as the person the run is for.
 * @param prefix - What the connection's name starts with, so a leftover is easy to find.
 * @returns The connection's id, for {@link removePostgresConnection}, and its name, for the node's `connection`.
 * @throws Error when ROCKETRIDE_PG_PASSWORD is not set.
 */
export async function addPostgresConnection(client: RocketRideClient, prefix: string): Promise<PostgresConnection> {
	// The password is a secret field, which may not be empty
	if (!PG_CONFIG.password) {
		throw new Error('Set ROCKETRIDE_PG_PASSWORD: the db_postgres node logs in with a keyring connection, whose password may not be empty');
	}
	const name = `${prefix}-${randomUUID().slice(0, 12)}`;
	const created = await client.credentials.create({
		type: 'postgres',
		scope: 'user',
		name,
		fields: { host: PG_CONFIG.host, port: PG_CONFIG.port, user: PG_CONFIG.user, mayWrite: true },
		secretFields: { password: PG_CONFIG.password },
		scopes: { database: [PG_CONFIG.database] },
	});
	return { id: created.id, name };
}

/**
 * Deletes a connection {@link addPostgresConnection} added; best effort.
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
