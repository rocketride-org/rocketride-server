---
title: "Connections (Python SDK)"
sidebar_label: Connections
description: "Manage the keyring connections that pipeline nodes use to reach outside services from Python, and pick the one each node runs on."
sidebar_position: 15
---

# Connections

A **connection** holds what a node needs to reach an outside service: an API key,
a database login, a sign-in. A node names the connection it runs on in the
pipeline file; the person who runs the pipeline (or their team, or their
workspace) provides a connection by that name. `client.credentials` manages
connections; these are the calls behind Settings > Agent Connections. Method
tables are in the [API reference](/clients/python/reference#credentials-clientcredentials).

**No call ever returns a secret.** Answers carry a connection's name, owner, type,
origin, plain fields and what it allows.

## What a connection is

A connection lives in the **keyring**, the server's sealed store of secrets. It
has:

- a **type**, such as `openai` or `postgres`: the kind of service it reaches. A
  node declares the type it takes.
- a **name**, such as `OpenAI` or `Sales DB`: what a node's config names.
- an **owner**, one of three **levels**:

  | Level | `scope` | Owner |
  | --- | --- | --- |
  | The person | `user` | the signed-in person |
  | A team | `team` | one team (`scopeId` says which) |
  | The workspace | `org` | the organization |

- its **fields**: plain fields (an endpoint, a region) and secret fields (an API
  key, a password). The keyring seals the secret fields together.
- what it **allows** (`scopes`): which values of the node's settings a node may
  use through it, such as which models or which databases.

### The name

A name is 1 to 64 characters: the letters A to Z in either case, digits, space,
`-`, `_` and `.`. Names compare without regard to case, so `sales db` names the
connection `Sales DB`. One owner cannot have two connections of one type whose
names differ only by case.

Each type has a **standard name**: the type's `label` with each character
outside `A-Z a-z 0-9 space - _ .` turned into a space, the ends trimmed, and
each run of spaces made one. `Anthropic` gives `Anthropic`; `SharePoint (app)`
gives `SharePoint app`. `types()` answers it as `standardName` (`None` when the
label holds no usable character). The connection screen offers it when a
connection is added, and the pipeline builder writes it into a newly dropped node
when a connection of that name is available. A run never assumes it: a node that
names nothing is refused.

## A node names its connection

In a pipeline file, a node names its connection with the `connection` key at the
root of its `config`:

```json
{ "id": "llm_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" } }
```

- `connection` is a string. By convention it is the first key of the config.
- It is never a parameter: no caller can choose it per request.
- A node takes a connection when its `services.json` has a `credentials` block.
  When the block has a `when`, the node takes a connection only while that
  holds. In a node's `services.json`:

  ```json
  "credentials": { "type": "http", "label": "HTTP API", "when": { "authType": ["connection"] } }
  ```

  Here the node's root setting `authType` must hold `connection`. A `connection`
  key on a node that takes none is refused:
  `Node "<id>": unknown config key "connection": the node takes no connection here`.
- `get_service()`, `get_services()` and the catalog carry the block's `when`, as
  `SERVICE_CREDENTIALS['when']`.
- A node that needs a connection and names none is refused at run time
  (`no_connection_name`). Publishing or deploying it is refused with
  `Node "<id>" takes a <Label> connection and names none: set the name of the connection it runs on`
  (for an app, the message starts with the file's path in the bundle and `: `).

A node's own settings never hold an API key, token, password, private key,
passphrase, a webhook URL that is itself the secret, or a connection string with a
login in it. Such a value is a field of the node's connection.

## How the name is found

- **A person's run**: their own connection of the node's type by that name, else
  their home team's, else their workspace's. The first one found is used. This
  holds for every pipeline they run, whoever published it. A person from another
  organization who runs a public pipeline uses their own organization's
  connections, never the publisher's.
- **A run with no person** (a schedule, a webhook, run-now) starts at the level the
  pipeline was published on. A team publication reads the team, then the
  workspace. A workspace or public publication reads the workspace. A personal
  publication reads its publisher's own three levels, and is refused
  (`TASK_AUTH_REQUIRED` with `reason` `'publisher_left'` and an empty `missing`)
  once that person is not a member of the organization.
- **Another caller using a running pipeline**: the name stored in that pipeline,
  looked up on the caller's own levels.
- **Nothing falls through.** A connection found by the name that is disabled,
  needs signing in again, or does not allow what the node asks for refuses the
  run, even when a level further up has a usable one.
- A connection or override added is found at the next start. An edit to a
  connection a run is using reaches that run; disabling or deleting it ends its
  use. This holds on the server process that takes the change and on every
  process its message reaches; a run on a process the message does not reach
  continues until it ends, and the failure is logged.

## What a connection allows

A node's author says, in the node's `services.json`, which of the node's own root
settings a connection may narrow. The block holds no allowed values:

```json
"credentials": { "type": "anthropic", "label": "Anthropic", "scopes": [{ "field": "model" }] }
```

The connection, in the keyring, holds what is allowed: `scopes` is a map from the
setting's name to what it allows.

```json
{ "model": ["claude-haiku-5-5", "claude-sonnet-5-5"] }
{ "model": "*" }
{ "database": ["sales", "inventory"] }
{ "tenant": ["acme"], "database": ["sales"] }
{ "size": { "min": 1, "max": 8 } }
```

`"*"` allows every choice, including ones added later. A setting absent from the
map allows nothing. A setting holds at most 256 values, each 1 to 256 characters.

How the setting is declared in `services.json` decides what the map holds for it:

| Declared as | Kind | The map holds |
| --- | --- | --- |
| an enum, a selector, or an array of enum | `choice` | `'*'`, or a list of choice values |
| a number with `minimum` and `maximum` | `number` | `{'min', 'max'}` inside the declared range |
| text, or an array of text | `text` | a list of values; a value holding `*`, `?`, `[` or `]` is a pattern, such as `logs-*` |

A new connection starts allowing everything: `'*'` for each choice setting, the
whole range for a number, and `['*']` (every value) for each text setting. A
`create` whose `scopes` leaves a setting out starts that setting the same way;
an empty list allows nothing.

- The node screen offers only what the selected connection allows. A model id
  typed by hand (the Custom choice) is accepted when the connection allows every
  choice (`"*"`) or lists that id among its choices; a choice list holds only
  declared choices, never patterns. A value of a text setting is accepted when
  the connection lists it or a pattern admits it. With exactly one
  allowed value the field is not shown and the node uses that value.
- The node checks every use. A scoped setting may be a parameter (a caller can
  pass a model with a request), and the node refuses what its connection does not
  allow. The server also checks the stored value at start and in validation, as
  an early warning.
- A node with no stored value for a scoped setting is not checked at start
  against the setting's default: it checks the value it actually uses, on each
  use. Its start is refused `not_allowed` only when the connection allows nothing
  for the setting.
- The PostgreSQL, MySQL and MariaDB connections have a plain boolean field
  `mayWrite` ("May write", true for a new connection: one that must only read
  sets it to false). With it false the node reads with the read-only login when
  the connection has one, else the main login, and refuses its own writes before
  anything is sent. With it true the node uses the main login for its reads too,
  a vector store's searches and the SQL a database node is given included; only
  the queries a database node generates (SQL a model wrote) run on the read-only
  login when the connection has one. Writes use the main login and need
  `mayWrite`.

## Sharing and overriding

| Level | To add, edit or delete |
| --- | --- |
| Your own (`user`) | no role |
| A team's (`team`) | an admin of that team (`team.admin`; an org admin holds it on every team) |
| The workspace's (`org`) | a workspace (org) admin |

- A connection provided for a team or the workspace is shared with every member
  of that level, in any pipeline they run, within what it allows. The screen
  says: "Everyone in &lt;team&gt; can use this connection in any pipeline they run."
  Only the name decides which connection a node gets.
- Adding one of your own with the same type and name as a team's or the
  workspace's is an **override**: yours is used wherever you run that name.
  Deleting yours puts you back on the one above. A team admin can override a
  workspace connection for the team in the same way.
- A connection may be renamed. The screen warns: "Pipelines that name &lt;old&gt; will
  no longer find this connection."
- `list()` rows carry `used`: true when it is the row your own lookup of that type
  and name finds. A team's or the workspace's that one of yours overrides is
  false.

A connection you cannot see, or may not change, is refused with one message
whatever the reason, so an answer never tells another organization's or person's
connection apart from none.

## The methods

Every argument but the connection id is keyword-only.

```python
who = await client.credentials.context()
# {'user': {id, name}, 'homeTeam': {id, name} | None, 'teamsAdministered': [{id, name}],
#  'workspace': {id, name}, 'workspaceAdmin': bool}
```

- `context()`: who you are to the connection screens: `user`, `homeTeam`,
  `teamsAdministered`, `workspace`, `workspaceAdmin`.

```python
types = await client.credentials.types()
anthropic = next(t for t in types if t['type'] == 'anthropic')
print(anthropic['label'], anthropic['standardName'])  # Anthropic Anthropic
```

- `types()`: each type, by label: `type`, `label`, `standardName`,
  `description`, `fields` (each with its `name` and `path`; `secret: True` on a
  secret one, `required: True` on a required one), `sendingFields` (the paths of the fields
  that decide where its key goes), and `scopes`: one entry per setting a
  connection may narrow, `{field, kind, title, choices?, min?, max?}`, each
  choice `{value, title, service, serviceTitle, serviceKind?, deprecated?}` (`serviceKind`: the first word of the
  service's `classType`, such as `llm`, `image` or `embedding`).

```python
for c in await client.credentials.list(type='anthropic'):
    print(c['scopeName'], c['name'], c['status'], c['canEdit'], c['used'], c['scopes'])
```

- `list(type=None, scope=None, status=None)`: every connection you can see: your
  own, your home team's, those of the teams you administer, and the workspace's;
  your own first, then each team's, then the workspace's, each by type and name.
  A row carries `id`, `scope`, `scopeId`, `scopeName`, `type`, `name`, `origin`,
  `status` (`active`, `disabled`, or `auth_required` for a sign-in to renew),
  `canEdit`, `used`, `fields`, `scopes`, `createdAt` and `updatedAt`.

```python
row = await client.credentials.get(connection_id)
print(row.get('secretFieldsHeld'))  # ['apikey']
```

- `get(credential_id)`: one row as `list()` shows it, plus `secretFieldsHeld`: the
  names of the secret fields it holds, sorted, never a value. When the server
  cannot say (a connection that is not active, or a saved secret that does not
  open), the answer carries `heldUnknown` and `heldUnknownReason` instead.

```python
created = await client.credentials.create(
    type='anthropic',
    scope='user',
    name='Anthropic',
    secret_fields={'apikey': anthropic_key},
    scopes={'model': ['claude-haiku-5-5', 'claude-sonnet-5-5']},
)
print(created['id'], created['status'])  # never the secret
```

- `create(type=, scope=, name=, secret_fields=, fields=None, team_id=None, scopes=None)`:
  adds a connection. `scope` is `'user'`, `'team'` or `'org'`; for `'team'`,
  `team_id` names a team you administer (your home team when omitted). `fields`
  are the plain fields and `secret_fields` the secret ones, keyed by the paths
  `types()` answers, every required one included. A field the type does not
  declare, a missing required field, or a name another connection of yours of
  that type already has (ignoring case) is refused.

```python
await client.credentials.update(connection_id, name='Prod Anthropic')
await client.credentials.update(connection_id, status='disabled')
await client.credentials.update(connection_id, scopes={'model': '*'})
```

- `update(credential_id, name=None, fields=None, secret_fields=None, clear_secret_fields=None, destination=None, status=None, scopes=None)`:
  the one way to rename a connection, enable or disable it, or change what it
  allows. `scopes` replaces the map; it is never inside `fields` (that is refused
  as `fields.scopes`). `secret_fields` sets the secret fields it names and keeps
  the others; `clear_secret_fields` removes optional ones and, on a change of
  credential mode, the old mode's held ones, a required one included. `status`
  is `'active'` or `'disabled'`.
- `delete(credential_id)`: deletes the connection. A node that names it then finds
  the next one of that name: your home team's after your own, then the
  workspace's.
- `test(credential_id)`: no connection type has a test today. The call checks
  that the connection is an active one you can see and answers
  `{ok: False, available: False, message}`, which says nothing about the key or
  the address: a wrong key shows on the node's first call.

Adding or changing a team's or the workspace's connection takes the roles in
[Sharing and overriding](#sharing-and-overriding).

### Sending a key: `destination` and `sendingTo`

A connection's key goes only where it was entered for.

- An update whose `fields` change a sending field of a connection that holds a
  key must carry the key again in `secret_fields`. The refusal has `code`
  `TASK_INVALID_ARGUMENT`, `field` `'fields.<first field>'`, `fields` naming every
  one, and `requires` `'secretFields'`.
- An update that sends `secret_fields` on a type with sending fields must also
  send `destination`: those sending fields as you checked them, such as
  `{'url': 'https://...'}`. A field left out is read as its declared default. The
  server refuses the key when the connection would send it anywhere else after
  the update. Without `destination` the refusal has `field` and `requires`
  `'destination'`; for a mismatch, `field` `'destination.<first field>'` and
  `fields` naming each. Nothing is written.

An update that carried a key answers `sendingTo`: where the key goes, as plain
sending fields, never a secret.

```python
from rocketride.core.exceptions import CommandException

try:
    updated = await client.credentials.update(
        connection_id,
        secret_fields={'apikey': new_key},
        destination={'url': 'https://qdrant.example.com'},
    )
    print('key goes to', updated['sendingTo'])
except CommandException as e:
    if e.requires == 'destination':
        print('the connection moved; read it again:', e.field, e.fields)
    raise
```

## When a run is refused

A run whose nodes cannot run on the connections they name is refused with `code`
`TASK_AUTH_REQUIRED`. The exception (`DAPException` and its subclasses) carries:

- `missing`: a tuple with one entry per node, so all of them can be fixed at
  once; empty for any other failure.
- `reason`: set only when no node is to blame: `'publisher_left'` (the publisher
  of a personal publication's unattended run left the organization). `missing`
  is then empty.
- `authUrl`: opens the Agent Connections page. `None` on a server with no public
  web address.

Each `missing` entry is `{node, type, label, name?, reason, level?, credentialId?, scopes?, text}`:
`name` is the name the node gives (absent for `no_connection_name`); `level` is
`user`, `team` or `org` when a connection was found; `credentialId` is present
only when you may see that connection; `scopes` is `[{field, value}]`, what is
not allowed, for `not_allowed`; `text` is the sentence. The message reads
`The pipeline needs a credential for "<node>" (<type>: <text>)`.

```python
from rocketride.core.exceptions import CommandException

try:
    await client.use(filepath='pipeline.pipe')
except CommandException as e:
    if e.code != 'TASK_AUTH_REQUIRED':
        raise
    if e.reason == 'publisher_left':
        print('The publisher of this pipeline left the organization.')
    for entry in e.missing:
        print(f'{entry["node"]}: {entry["text"]} ({entry["reason"]})')
    if e.authUrl:
        print('Set up connections at', e.authUrl)
```

The reasons, and what fixes each, are in
[Error Handling](/clients/python/errors#connection-refusals).

### Before a run: validation

`client.validate(...)` of a pipeline answers `credentials`: one entry per node
that takes a connection with its config as it is, `{node, type, label, name, status, reason?, message?, level?, connection?, missing?}`
(`CREDENTIAL_BINDING`). A validate of an app's own pipe by reference (`app=...`)
answers `errors` and `warnings` only. `name` is the name the node gives, or
`None`. `status` is:

- `bound`: the name finds an active connection that allows what the node asks
  for;
- `insufficient`: it finds one that does not (`not_allowed` or
  `connection_mismatch`);
- `unchecked`: the server has no keyring (`no_keyring`);
- `unbound`: any other reason.

`connection` is `{id, name}` when you may see the connection found. Validation
writes nothing, needs no project id, and checks a single component the same way
as a whole pipeline. A deprecated setting or choice appears under `warnings`.

The start reply's `credentials` (from `use()` and `submit()`) names the connection
each node runs on: `{<node id>: {id, name, level}}` (`NodeConnection`).

## Consent

Before the first run, the owner of each connection a run will use is asked, for:

- an agent or app published by another organization;
- a pipeline sent by an installed app or by the AI assistant;
- any run in which a node that takes a connection is not a platform node (its
  provider namespace is not `rocketride`), even inside your own organization.
  Such a node receives the key itself.

No question is asked for a pipeline you build and Play with your own key, one
published inside your organization, or one published by RocketRide, when every
node that takes a connection is a platform node; nor for a run with no person
behind it, nor on the open-source server.

The question lists each connection the run will use and what for. The answers are
allow this agent, trust this publisher, or cancel. "Trust this publisher" never
covers a node that is not a platform node. An app is asked for once, as a whole.

The owner of the connection the name finds answers: you for your own, a team
admin for the team's, a workspace admin for the workspace's. A member who is not
an admin can send the request to the admins, where it waits, or override with
their own connection. Consent is asked again when a later version uses another
connection or asks for more (a wider setting), or when the name finds a different
connection than the one allowed. Every grant and waiting request is listed in
Settings ("Allowed agents and publishers"); revoking a grant ends the runs that
rest on it, and their next start asks again. A revoke ends the runs on the server
process that takes it and on every process its message reaches; a run on a
process the message does not reach continues until it ends, and the failure is
logged.

A run refused for consent is `TASK_AUTH_REQUIRED` with a `consent` object beside
`missing`:

```python
{
    'subject': {'kind': 'pipeline', 'publisherOrgId': ..., 'publisher': ..., 'name': ..., 'version': ...},
    'uses': [
        {
            'node': ...,
            'type': ...,
            'label': ...,
            'name': ...,
            'level': ...,
            'connectionId': ...,
            'settings': ...,
            'platformNode': ...,
            'answerable': ...,
            'granted': ...,
        }
    ],
}
```

`subject['kind']` is `'pipeline'` or `'app'`. Each use not granted has a
`missing` entry with reason `consent_needed` or `admin_consent_needed`.
Validation never reports consent.

`client.consent` answers it (command `rrext_consent`):

- `answer(subject, uses, *, scope='subject')`: allows each use you may answer
  for, `scope='subject'` (allow this agent) or `'publisher'` (trust this
  publisher). It answers `{'grants': [...], 'refused': [...]}`; each refused use
  carries its `text`.
- `request(subject, uses)`: for a team's or the workspace's connection you may
  not answer for, a request that waits for that level's admins. It answers
  `{'requests': [...], 'refused': [...]}`.
- `list()`: `{'grants': [...], 'requests': [...]}`, the grants you may revoke and
  the waiting requests you may answer, each with an `id`.
- `revoke(id)`: ends the live runs that rest on the grant, each stopped with
  reason `consent revoked` (a run another grant still covers goes on), and the
  next start it covered asks again. `refuse(id)`: turns a waiting request down.
- `ConsentApi.answer_for(question)` (`from rocketride.consent import ConsentApi`):
  the `(subject, uses)` to answer for every use of a question you may answer
  and have not.

```python
from rocketride.consent import ConsentApi
from rocketride.core.exceptions import CommandException

try:
    await client.use(filepath='agent.pipe')
except CommandException as e:
    if e.code != 'TASK_AUTH_REQUIRED' or not e.consent:
        raise
    subject, uses = ConsentApi.answer_for(e.consent)
    await client.consent.answer(subject, uses)  # allow this agent

listed = await client.consent.list()
for grant in listed['grants']:
    await client.consent.revoke(grant['id'])
```

## What a version uses

When a pipeline version is published or an app version deployed, the server reads
the pipeline (every pipeline in an app's bundle) and records `uses` in the
version's metadata: one entry per node that takes a connection (`ConnectionUse`):

```python
{
    'node': 'llm_1',
    'title': ...,
    'provider': 'rocketride.llm_openai',
    'type': 'openai',
    'label': 'OpenAI',
    'name': 'OpenAI',
    'settings': {'model': 'gpt-6.2-sol'},
    'platformNode': True,
}
```

`title` is the node's title (the component's name, else its service's title).
`settings` holds each scoped setting with its stored value; `platformNode` is true
for a node whose provider is in the `rocketride` namespace. An app's entries also
carry `pipe`, the file's path in the app's bundle. The author cannot set or change it. A version with no
`uses` was made before the record existed: read it as "not recorded", never as
"uses nothing".

`uses` is answered by the publish and deploy replies, `client.deploy.list()` and
`get()` (`Deployment['uses']`), `client.deploy.versions()`
(`DeployArtifact['uses']`), `client.list_deployments(app_id)`, and the catalog
and app detail entries.

Publishing to a level answers `unavailable`: the uses whose type and name no
active connection provides at that level or above (a team publication: the team,
then the workspace; a workspace or public publication: the workspace; a personal
publication: the publisher's own three levels). Each entry carries `reason`. On a
server that keeps consents, a use that is provided but whose node is not a platform
node is listed too, with `reason` `admin_consent_needed`, until the connection's
owner allows that node for the pipeline. Consent alone does not make the node
run: at start the connection must still be found, turned on, signed in and allow
the node's settings. It warns; it never blocks.

```python
deployment = await client.deploy.deploy(project_id, version, team_id)
for use in deployment.get('unavailable', []):
    if use['reason'] == 'admin_consent_needed':
        print(f'{use["node"]} needs the owner of its {use["label"]} connection "{use["name"]}" to allow it')
    else:
        print(f'{use["node"]}: its {use["label"]} connection is not available to this audience ({use["reason"]})')
```

It is returned by `client.deploy.deploy(project_id, version, team_id)`
(`Deployment['unavailable']`), `client.deploy.add(..., deploy_to=...)`
(`PublishResult['unavailable']`), and `client.publish_app(app_id, version, target)`
(`{publish, uses?, unavailable?}`).

The page that shows an app's or pipeline's README ends with "What this agent
uses", drawn from `uses`, and says which of those connections the reader already
has.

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

## Credential modes and sign-in connections

A type that signs in more than one way has a credential mode: the connection
states one in its field `credentialMode`, and each mode holds its own fields,
stored as `<mode>.<name>` (the fields every mode shares keep their names). A
node is handed the mode, the shared fields and its mode's fields by their short
names. A save that states no mode, lacks a field its mode requires or holds a
field of another mode is refused. A node that takes only some modes of its type
lists them in its `credentials` block's `credentialModes`, and a connection in
another mode is refused for it (`connection_mismatch`). A node that takes
exactly one mode, and not the type's default mode (its `credentialMode`
field's `default`), names its connection, by default, the type's standard name
then that mode's title (`Google API key`). Every other node names it the bare
standard name (`Google`): a node that takes only the type's default mode, one
that takes several modes or lists none, and any node of a type without modes.

The types `google` (label `Google`) and `microsoft` (label `Microsoft 365`) are
sign-in connections in their `user` mode: a person signs in on the connection
screen (a popup on the web, the system browser in VS Code). The grant is the
connection's secret field `user.grant` (a node reads it as `grant`); the
accesses it covers are its `scopes`. Signing in again replaces the grant. The
grant is never in a pipeline file and never a node setting. The server
refreshes the access token; when the provider refuses it, the connection's
status becomes `auth_required` and runs that name it are refused
`sign_in_needed` until its owner signs in again.

Their other modes hold a key of their own, which no one signs in for: a Google
connection's `serviceAccount` mode holds a Google Cloud service account's key
(`serviceAccount.serviceAccountKey`), optionally the Google Cloud project the
Cloud nodes work in when it is not the key's (`serviceAccount.projectId`), and,
for the Google Workspace nodes, the user it acts for
(`serviceAccount.actAsUser`), and its `apiKey` mode a Gemini
API key (`apiKey.apikey`); a Microsoft 365 connection's `app` mode holds an
Entra app's tenant, client ID and secret (`app.tenantId`, `app.clientId`,
`app.clientSecret`) and the one user it acts for (`app.userPrincipalName`).
`sharepoint` stays a type of its own.

## Types

From `rocketride.types`: `ConnectionsContext`, `ConnectionsTeam`,
`CredentialTypeInfo`, `CredentialSummary`, `CredentialRecord`,
`CredentialScope` (`'user' | 'team' | 'org'`), `CredentialStatus`
(`'active' | 'disabled' | 'auth_required'`), `CredentialTestResult`,
`CredentialTargetResult`, `NodeConnection`, `ConnectionUse`,
`CREDENTIAL_BINDING` and `CREDENTIAL_BINDING_REASON`. `MissingCredential` is in
`rocketride.core.exceptions`.

A refused call raises `CommandException`; see
[Error Handling](/clients/python/errors).
