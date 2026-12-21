---
title: Connections
sidebar_position: 15
---

# Connections

Manage the keyring credentials that pipeline nodes use to reach outside
services, and choose which one each node runs on. Accessed via
`client.credentials`; method tables in the
[API reference](/clients/typescript/reference#credentials-clientcredentials).
These are the calls behind Settings > Agent Connections.

## The model

A node that reaches an outside service (a vector store, a database, a model
provider) declares a **credential type**, such as `qdrant`. A **connection** is a
keyring credential of one type, owned by one **level**:

| Level | `scope` | Owner |
| --- | --- | --- |
| The person | `user` | the signed-in person |
| A team | `team` | one team (`scopeId` says which) |
| The workspace | `org` | the organization |

Neither the `.pipe` nor the node's config names a connection. Instead, each level
**chooses**, per node of an agent (a pipeline), one of its own connections. A run
resolves a node for its person by a ladder:

1. the person's own choice for that node, else
2. their home team's choice, else
3. the workspace's choice.

The first level that chose decides. A choice whose connection is gone, disabled or
of another type is not passed over for a lower level's: the run is refused for that
node, and that level changes its choice. When no level chose, the run is refused
too; nothing is chosen automatically, not even an only connection.

A node is listed for choosing once the server has recorded what it needs, which it
does when the pipeline is validated or run.

**No call ever returns a secret.** Answers carry a connection's name, owner, type,
origin, non-secret fields and scopes. Which secret fields a connection holds is not
answered either.

## Who may change what

| Level | To add, change, delete, or choose for it |
| --- | --- |
| Your own (`user`) | no role |
| A team's (`team`) | team admin (`team.admin` on that team; an org admin holds it on every team) |
| The workspace's (`org`) | org admin |

`list()` marks each connection with `canEdit`. A connection you cannot see, or may
not change, is refused with one message whatever the reason, so an answer never
tells another org's or person's connection apart from none.

## The screens: context, types, agents

```typescript
const who = await client.credentials.context();
// { user: {id, name}, homeTeam: {id, name} | null, teamsAdministered: [{id, name}],
//   workspace: {id, name}, workspaceAdmin: boolean }

const types = await client.credentials.types();
for (const t of types) console.log(t.type, t.label, t.fields.map((f) => f.path));

const agents = await client.credentials.agents();
for (const agent of agents) {
	for (const node of agent.nodes) console.log(agent.key, node.nodeId, node.type, node.scopes, node.choices);
}
```

- `context()`: who you are to these screens: your home team (whose choices your
  runs fall back to), the teams you administer, and whether you administer the
  workspace.
- `types()`: every credential type, sorted by label. Each has `fields` (the type's
  field definitions, each with its `name` and `path`; `secret: true` on a secret
  one, `required: true` on a required one), `sendingFields` (the paths of the
  fields that decide where its key goes: every non-secret field but `scopes`), and
  `scopePatterns: true` on a type whose scopes may be patterns (`*` is every
  bucket, collection or database it reaches).
- `agents()`: every published agent of the org, plus your own dev pipelines (never
  another person's), each with the nodes that need a connection. A node carries
  its type, the `scopes` it needs (scope names and targets, such as a collection's
  name; a connection must allow each), and `choices`: `{ user?, teams: { [teamId]:
  connectionId }, org? }` for the levels you see. A level absent from `choices`
  chose none.

## Choosing

`choose(agentKey, nodeId, changes)` sets or clears one node's choice at one or
more levels, one change per level:

```typescript
import type { NodeChoiceChange } from 'rocketride';

const mine = await client.credentials.list({ scope: 'user', type: 'qdrant' });
const changes: NodeChoiceChange[] = [{ level: { kind: 'user' }, connectionId: mine[0].id }];
const home = who.homeTeam;
// Also clear the home team's choice, but only where this person may change it (a team admin, or an org
// admin): every level in one call is checked before any is kept, so one refused level refuses them all
if (home && (who.workspaceAdmin || who.teamsAdministered.some((t) => t.id === home.id))) {
	changes.push({ level: { kind: 'team', teamId: home.id }, connectionId: null });
}
const choices = await client.credentials.choose(agents[0].key, 'qdrant_1', changes);
console.log(choices); // { user: '...', teams: {}, ... }
```

A level is `{ kind: 'user' }`, `{ kind: 'team', teamId }` or `{ kind: 'org' }`;
each level appears once. `connectionId` must be one of that level's own
connections, active and of the node's type; `null` clears the level's choice.
Every level and connection is checked before any choice is kept. Returns the
node's choices as they now are.

`allow(credentialId, scopes)` adds scopes or targets to what a connection allows,
keeping the ones it has. When a run is refused because a chosen connection lacks
access, the refusal (`TASK_AUTH_REQUIRED`, one `missing` entry per node) names the
connection and what it is missing, and `allow` takes exactly that. The connection
is named only when you can view it:

```typescript
import { CommandException } from 'rocketride';

try {
	await client.use({ filepath: './pipeline.pipe' });
} catch (err) {
	if (!(err instanceof CommandException) || err.code !== 'TASK_AUTH_REQUIRED') throw err;
	for (const entry of err.missing ?? []) {
		// '/per-call' is a marker, not a name to allow
		const needed = (entry.scopes ?? []).filter((s) => s !== '/per-call');
		// Nothing allow can fix here (no connection chosen, one you cannot view, or no scope to add): the refusal stands
		if (!entry.credentialId || !needed.length) throw err;
		await client.credentials.allow(entry.credentialId, needed);
	}
	// Every missing scope is now allowed: run again
	await client.use({ filepath: './pipeline.pipe' });
}
```

`allow` needs the same role as `update` on the connection, takes at least one
scope, and is refused for a type that holds no scopes. A connection allows at most
256 scopes. A per-call node's `scopes` can hold `/per-call`, a marker rather than a
name; `allow` refuses it.

`*`, `?`, `[` and `]` are pattern characters in a scope: `*` is any run of
characters, `?` one, `[abc]` or `[a-z]` one of those, `[!x]` one that is not. A
scope holding one is always a pattern, never the name it spells: `db*prod` admits
`db_test_prod` and is no grant of a database literally named `db*prod`. A
database, bucket, collection or user whose name contains one of these characters
cannot be reached through a connection; a node that names one is refused at
validation and at start.

## Managing connections

### Create

`create` takes one params object (`CreateCredentialParams`):

```typescript
const created = await client.credentials.create({
	type: 'qdrant',
	scope: 'user',
	name: 'My Qdrant',
	fields: { url: 'https://qdrant.example.com', scopes: ['invoices'] },
	secretFields: { apikey: 'my-api-key' },
});
console.log(created.id, created.status); // a summary; never the secret
```

- `scope`: `'user'`, `'team'` or `'org'`. For `'team'`, `teamId` names a team you
  administer; your home team when omitted.
- `fields`: the non-secret fields, keyed by the paths `types()` answers, every
  required one included. For a type with scopes, `scopes` among them is what the
  connection allows.
- `secretFields`: the secret fields by path, every required one included, each
  non-empty. The keyring seals them together. `{}` is accepted only for a type that
  requires no secret field.
- A field the type does not declare, a secret field sent as a plain one or the
  reverse, a missing required field, or a name another connection already has, is
  refused. The connection's origin is its type's; the call takes none.

Returns a `CredentialSummary`: `id`, `scope`, `scopeId`, `scopeName`, `type`,
`name`, `origin`, `status`.

### List

```typescript
for (const c of await client.credentials.list({ type: 'qdrant', status: 'active' })) {
	console.log(c.scopeName, c.name, c.scopes, c.canEdit, c.usedBy);
}
```

Every connection you can see, whatever its status: your own first, then each
team's (your home team's, then those of the teams you administer), then the
workspace's; within each, by type and then name. Each filter (`type`, `scope`,
`status`) is optional. Each row carries `fields`, `scopes`, `status` (`active`,
`disabled`, or `auth_required` for a sign-in to renew), `createdAt`, `updatedAt`,
`canEdit`, and `usedBy` (how many node choices name it, at any level, in any agent).

### Get

`get(credentialId)` answers one connection as the list shows it, with which secret
fields it holds: `secretFieldsHeld`, their names sorted, never a value. When the
server cannot say (a connection that is not active, or a saved secret that does
not open), the answer carries `heldUnknown` and `heldUnknownReason` instead,
never both, so "holds nothing" is never read from an unknown. A connection you
cannot see is refused as an id no connection has.

```typescript
const row = await client.credentials.get(connectionId);
console.log(row.secretFieldsHeld, row.heldUnknownReason);
await client.credentials.update(connectionId, { clearSecretFields: ['readPassword'] });
```

### Update

```typescript
await client.credentials.update(connectionId, { name: 'Prod Qdrant' });
await client.credentials.update(connectionId, { status: 'disabled' });
```

`update(credentialId, changes)` takes an `UpdateCredentialParams` object
(`name?`, `fields?`, `secretFields?`, `destination?`, `status?`, `scopesLoaded?`)
and sends only the changes given; at least one of `name`, `fields`,
`secretFields` or `status` is needed. Same roles as creating at that level.

- `fields` replaces the non-secret fields whole, so include every required one.
  For a type with scopes, `scopes` among them replaces what it allows; without it
  the scopes are kept. The fields of a connection that is not active change only
  with new `secretFields`.
- `secretFields` sets the secret fields it names: each replaces its own, and
  every other secret field the connection holds is kept, so changing a database
  login's password keeps its read-only password and client key. An update whose
  `fields` change where the key goes (below) replaces them whole instead, so
  include every required one there. `{}` is refused, since it would change
  nothing; to remove a field, name it in `clearSecretFields`.
- `clearSecretFields` names held optional secret fields to remove, at least one,
  none of them also in `secretFields`; the others are kept. A required one is
  refused: it can only be replaced. One the connection does not hold removes
  nothing.
- `status`: `'active'` or `'disabled'` (`auth_required` is the keyring's to set).
- `scopesLoaded`: beside `fields` holding `scopes`, the scopes as you read them
  before this edit. Only your removals and additions are then applied, to the
  scopes stored at the time of the write, so a scope someone else allowed in the
  meantime is kept, unless your edit removes that same scope: a removal is
  applied to whatever is stored then, even a scope removed and allowed again in
  between.

```typescript
const row = (await client.credentials.list()).find((c) => c.id === connectionId)!;
await client.credentials.update(connectionId, {
	fields: { ...row.fields, scopes: [...row.scopes, 'receipts'] },
	scopesLoaded: row.scopes,
});
```

#### Sending a new key: `destination` and `sendingTo`

A connection's key goes only where it was entered for. Two rules follow:

- An update whose `fields` change a sending field (any non-secret field but
  `scopes`) of a connection that holds a key must carry the key again in
  `secretFields`. The refusal has `code`
  `TASK_INVALID_ARGUMENT`, `field` `'fields.<first field>'`, `fields` naming every
  one, and `requires` `'secretFields'`.
- An update that sends `secretFields` on a type
  with sending fields must also send `destination`: those sending fields as you
  checked them, such as `{ url: 'https://...' }`. A field you leave out is read as
  its declared default. The server refuses the key when the connection would send
  it anywhere else after this update (for example, someone moved the connection
  after you read it). Without `destination` the refusal has `field`
  `'destination'` and `requires` `'destination'`; for a mismatch, `field`
  `'destination.<first field>'`, `fields` naming each, and `requires`
  `'destination'`. Nothing is written. A type with no sending fields needs no
  `destination`.

An update that carried a key answers `sendingTo`: where the key now goes, as plain
sending fields, never a secret.

```typescript
import { CommandException } from 'rocketride';

const row = (await client.credentials.list()).find((c) => c.id === connectionId)!;
const kind = (await client.credentials.types()).find((t) => t.type === row.type)!;
const blank = (v: unknown) => v == null || v === '';
const defaults = new Map(kind.fields.map((f): [string, unknown] => [String(f.path), f.default]));
const destination: Record<string, unknown> = {};
for (const name of kind.sendingFields ?? []) {
	const value = blank(row.fields[name]) ? defaults.get(name) : row.fields[name];
	if (!blank(value)) destination[name] = value;
}

// Check every sending field is where you mean the key to go before you send it
const approved: Record<string, unknown> = { url: 'https://qdrant.example.com' };
const same = Object.keys({ ...approved, ...destination }).every((n) => destination[n] === approved[n]);
if (!same) throw new Error(`connection points at ${JSON.stringify(destination)}`);

try {
	const updated = await client.credentials.update(connectionId, { secretFields: { apikey: newKey }, destination });
	console.log('key goes to', updated.sendingTo);
} catch (err) {
	if (err instanceof CommandException && err.requires === 'destination') {
		console.log('the connection moved; read it again:', err.field, err.fields);
	}
	throw err;
}
```

Echoing the stored fields back unchecked states whatever someone else last set, so
check them, as above.

### Delete

```typescript
await client.credentials.delete(connectionId);
```

Deletes the connection and every choice of it. Same roles as `update`.

## TLS and CA certificates

- **S3 and Azure Blob connections** always verify TLS certificates.
  `verifyCertificate` is removed and refused if sent (`fields names
  verifyCertificate: no field of a s3 connection` / `azure_blob`). For a private
  or self-signed store, supply its certificate in the connection's CA
  certificate field (on Windows for S3, install it in the Windows certificate
  store).
- **Exclusive CA trust:** setting a server CA (`caCertificate`, or `sslrootcert`
  for MySQL and MariaDB when TLS mode is `verify-ca`, `verify-full`, or
  `require` with a CA) on a Qdrant, Hotdata, MySQL/MariaDB, HydraDB, or Cognee
  connection trusts that CA and `RR_OUTBOUND_CA_FILE` only (not public roots
  alongside them, matching Postgres, Chroma, and Milvus). On MySQL and MariaDB,
  `prefer` with a client certificate `sslcert` upgrades to `require` and builds
  a TLS context that loads `sslrootcert`, but uses `CERT_NONE` and does not
  verify the server certificate; set TLS mode to `verify-full` when server
  identity must be verified. Plain `prefer` (the default, without `sslcert`),
  `allow`, and `disable` do not build that TLS context or load `sslrootcert`.
  Clear the CA field if the server uses a public certificate.
- **Hosted server, public databases:** on the hosted RocketRide server, a
  MySQL, MariaDB, or PostgreSQL connection whose host is on a public address,
  or cannot be resolved, runs with TLS mode `verify-full` whatever mode it
  stores; one on a private address keeps its own mode. For those connections
  the `prefer`, `allow`, and `disable` exceptions above do not apply: the node
  verifies the server's certificate and name and loads `sslrootcert`, so a
  stored CA that is not valid PEM or is over 64 KB stops the node at start.
- **CA field validation and limit:** connection CA fields (`caCertificate`,
  `sslrootcert`) must contain valid PEM certificate text and are capped at
  64 KB. This is enforced on save and at node start whenever the node loads the
  CA (every node except S3 and Azure Blob Storage, whose engine still loads an
  existing stored CA over 64 KB until the connection is saved again, and
  MySQL/MariaDB in `prefer` without `sslcert`, `allow`, or `disable` mode where
  `sslrootcert` is not loaded, except on the hosted server as described
  above). Put larger provider bundles in the server's
  `RR_OUTBOUND_CA_FILE` (capped at 256 KiB at server start; keep only the
  required CAs if a bundle exceeds that limit; for S3 on Windows, install them
  in the Windows certificate store instead, as S3 on Windows does not apply CA
  files).

## Testing a connection

```typescript
const result = await client.credentials.test(connectionId);
// { ok: false, available: false, message: 'Testing is not available for qdrant' }
```

The current server does not test connections: for every type it answers `ok`
`false`, `available` `false`, and a message that testing is not available. That is
not a verdict on the connection; a node reaches its provider itself, with its
connection's fields. The connection must be an active one of one of your levels.

`test(credentialId, scopes?, node?)`: `scopes` and `node` are for compatibility
only, and the current server ignores both. The result's `results` and `untested`
properties, and the per-target fields inside `results`, come only from an older
server that ran tests.

## Types

Exported from `rocketride`: `ConnectionsContext`, `ConnectionsTeam`,
`CredentialTypeInfo`, `AgentConnections`, `AgentNode`, `NodeChoices`,
`NodeChoiceChange`, `ConnectionLevel`, `CredentialSummary`, `CredentialRecord`,
`CreateCredentialParams`, `UpdateCredentialParams`, `CredentialListFilter`,
`CredentialScope` (`'user' | 'team' | 'org'`), `CredentialStatus`
(`'active' | 'disabled' | 'auth_required'`), `CredentialTestResult`,
`CredentialTargetResult`.

A refused call throws `CommandException`; see
[Error Handling](/clients/typescript/errors).
