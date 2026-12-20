---
title: Connections
sidebar_position: 15
---

# Connections

Manage the keyring credentials that pipeline nodes use to reach outside
services, and choose which one each node runs on. Accessed via
`client.credentials`; method tables in the
[API reference](/clients/python/reference#credentials-clientcredentials).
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

Neither the `.pipe` nor the node's config names a connection. A **use** is one
node of an app or agent (a pipeline) that reaches a service: it declares a type and
the scopes it needs. Each level has one **default** connection per type: the one
the level set (`set_default`), else, with none set or the one set not usable, the
level's oldest connection of the type that a run can use. So the first connection a
level adds is its default with nothing to set, and when a default is deleted the
next oldest takes over.

A run resolves a use for its person by one ladder:

1. the connection of their own they chose for that use, else
2. their own default for the type, else
3. their home team's default for the type, else
4. the workspace's default for the type.

A connection a run cannot use (disabled, needing a new sign-in, of another type,
with a `problem`) is skipped at every rung: the walk goes on to the next. When no
rung gives one, the run is refused for that use. A run with no person (unattended)
starts at the publication's team's default.

A person may choose, for one use, only one of their own connections of the use's
type. Teams and the workspace do not choose per use: they own connections and a
default. While you have a connection of your own of the type, the team's and the
workspace's are listed and never used; while your home team has one, the
workspace's is listed and never used.

A use is listed once the server has recorded what it needs, which it does when the
pipeline is validated or run.

**No call ever returns a secret.** Answers carry a connection's name, owner, type,
origin, non-secret fields and scopes. Which secret fields a connection holds is not
answered either.

## Who may change what

| Level | To add, change, delete, or set its default |
| --- | --- |
| Your own (`user`) | no role |
| A team's (`team`) | team admin (`team.admin` on that team; an org admin holds it on every team) |
| The workspace's (`org`) | org admin |

Choosing a connection for one use (`use`) is always your own, for your own runs.

`list()` marks each connection with `canEdit`. A connection you cannot see, or may
not change, is refused with one message whatever the reason, so an answer never
tells another org's or person's connection apart from none.

## The screens: context, types, overview

```python
who = await client.credentials.context()
# {'user': {id, name}, 'homeTeam': {id, name} | None, 'teamsAdministered': [{id, name}],
#  'workspace': {id, name}, 'workspaceAdmin': bool}

types = await client.credentials.types()
for t in types:
    print(t['type'], t['label'], [f['path'] for f in t['fields']])

overview = await client.credentials.overview()
for use in overview['uses']:
    using = use['using']
    print(use['agentKey'], use['nodeId'], use['type'], using['name'] if using else 'needs a connection', use['missing'])
```

- `context()`: who you are to these screens: your home team (whose defaults your
  runs fall back to), the teams you administer, and whether you administer the
  workspace.
- `types()`: every credential type, sorted by label. Each has `fields` (the type's
  field definitions, each with its `name` and `path`; `secret: True` on a secret
  one, `required: True` on a required one), `sendingFields` (the paths of the
  fields that decide where its key goes: every non-secret field but `scopes`), and
  `scopePatterns: True` on a type whose scopes may be patterns (`*` is every
  bucket, collection or database it reaches).
- `overview()`: everything these screens show, resolved by the server for you, in
  one answer (`CredentialsOverview`):
  - `ctx`: exactly what `context()` answers.
  - `connections`: your own, your home team's and the workspace's (not those of
    other teams you administer), each as `list()` shows it, with `isDefault` and
    `usedBy` (how many of your uses resolve to it).
  - `uses`: every published agent and app of the org, plus the pipelines you sent
    (never another person's; a copy you sent of a published agent is listed under
    that agent's key, as your copy needs it), one entry per node that needs a connection, sorted by
    `agentKey` then position. Each `CredentialUse` carries `agentKey`,
    `agentName`, `kind` (`'app'` for an `app:` key, else `'agent'`), `nodeId`,
    `nodeTitle`, `type`, the `scopes` it needs (scope names and targets, such as a
    collection's name; a connection must allow each), and:
    - `using`: the connection the ladder gives you now (`credentialId`, `name`,
      `scope`, `scopeId`, `scopeName`), or `None` when none does and the use needs
      your attention. Read it as it is: it is the server's answer, never work it out
      on the client.
    - `missing`: the scopes the use needs that `using` does not allow; `[]` when
      none, or when nothing resolves.
    - `choice`: your own choice for this use as stored, or `None`.
    - `options`: what the use may reach, in order: the workspace's default for the
      type, your home team's, then each of your own that a run can use, oldest
      first. Each `CredentialUseOption` has `selectable` (True only for your own),
      `isDefault`, `canEdit`, and a `note` when something needs saying (`team
      connection is used`, `your connection is used`).

## Choosing

`use(agent_key, node_id, credential_id)` sets what your own runs use for one use;
`None` clears your choice, and the ladder answers from your default:

```python
overview = await client.credentials.overview()
use = next(u for u in overview['uses'] if u['nodeId'] == 'qdrant_1')
pick = next(o for o in use['options'] if o['selectable'] and o['name'] == 'Prod Qdrant')
chosen = await client.credentials.use(use['agentKey'], use['nodeId'], pick['credentialId'])
print(chosen)  # {'agentKey': '...', 'nodeId': 'qdrant_1', 'choice': '...'}
await client.credentials.use(use['agentKey'], use['nodeId'], None)  # back to your default
```

The connection must be your own (`user`), active, and of the use's type; any other
is refused. Choosing your current default for the type stores nothing (it clears a
stored choice), since the ladder gives the same answer, so `choice` comes back
`None`. Returns `{'agentKey', 'nodeId', 'choice'}` (`CredentialUseChoice`).

`set_default(credential_id)` makes a connection its level's default for its type,
with the same roles as `update`. It returns the connection as `list()` shows it,
with `isDefault: True`:

```python
made = await client.credentials.set_default(connection_id)
print(made['isDefault'])  # True
```

`allow(credential_id, scopes)` adds scopes or targets to what a connection allows,
keeping the ones it has. When a run is refused because the connection a node uses lacks
access, the refusal (`TASK_AUTH_REQUIRED`, one `missing` entry per node) names the
connection and what it is missing, and `allow` takes exactly that. The connection
is named only when you can view it:

```python
from rocketride.core.exceptions import CommandException

try:
    await client.use(filepath='pipeline.pipe')
except CommandException as e:
    if e.code != 'TASK_AUTH_REQUIRED':
        raise
    for entry in e.missing:
        # '/per-call' is a marker, not a name to allow
        needed = [s for s in entry.get('scopes', []) if s != '/per-call']
        if 'credentialId' not in entry or not needed:
            # Nothing allow can fix here (no connection to use, one you cannot view, or no scope
            # to add): the refusal stands
            raise
        await client.credentials.allow(entry['credentialId'], needed)
    # Every missing scope is now allowed: run again
    await client.use(filepath='pipeline.pipe')
```

`allow` needs the same role as `update` on the connection, takes at least one
scope, and is refused for a type that holds no scopes. `scopes` is a list, each
entry granted exactly as given: one scope is `['logs-*']`, and a bare text
(`'logs-*'`) raises `TypeError` rather than being read as its characters (one of
which, `*`, would allow every target). The same holds for `test`'s `scopes` and
`update`'s `scopes_loaded` and `clear_secret_fields`. A connection allows at most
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

All arguments are keyword-only:

```python
created = await client.credentials.create(
    type='qdrant',
    scope='user',
    name='My Qdrant',
    fields={'url': 'https://qdrant.example.com', 'scopes': ['invoices']},
    secret_fields={'apikey': 'my-api-key'},
)
print(created['id'], created['status'])  # a summary; never the secret
```

- `scope`: `'user'`, `'team'` or `'org'`. For `'team'`, `team_id` names a team you
  administer; your home team when omitted.
- `fields`: the non-secret fields, keyed by the paths `types()` answers, every
  required one included. For a type with scopes, `scopes` among them is what the
  connection allows.
- `secret_fields`: the secret fields by path, every required one included, each
  non-empty. The keyring seals them together. `{}` is accepted only for a type that
  requires no secret field.
- A field the type does not declare, a secret field sent as a plain one or the
  reverse, a missing required field, or a name another connection already has, is
  refused. The connection's origin is its type's; the call takes none.

Returns a summary: `id`, `scope`, `scopeId`, `scopeName`, `type`, `name`,
`origin`, `status`, and `isDefault` (the first connection a level adds of a type is
its default).

### List

```python
for c in await client.credentials.list(type='qdrant', status='active'):
    print(c['scopeName'], c['name'], c['scopes'], c['canEdit'], c['usedBy'])
```

Every connection you can see, whatever its status: your own first, then each
team's (your home team's, then those of the teams you administer), then the
workspace's; within each, by type and then name. Each filter (`type`, `scope`,
`status`) is optional. Each row carries `fields`, `scopes`, `status` (`active`,
`disabled`, or `auth_required` for a sign-in to renew), `createdAt`, `updatedAt`,
`canEdit`, `usedBy` (how many node choices name it, in any agent), and
`isDefault` (whether it is its level's default for its type).

### Get

`get(credential_id)` answers one connection as the list shows it, with which secret
fields it holds: `secretFieldsHeld`, their names sorted, never a value. When the
server cannot say (a connection that is not active, or a saved secret that does
not open), the answer carries `heldUnknown` and `heldUnknownReason` instead,
never both, so "holds nothing" is never read from an unknown. A connection you
cannot see is refused as an id no connection has.

```python
row = await client.credentials.get(connection_id)
print(row.get('secretFieldsHeld'), row.get('heldUnknownReason'))
await client.credentials.update(connection_id, clear_secret_fields=['readPassword'])
```

### Update

```python
updated = await client.credentials.update(connection_id, name='Prod Qdrant')
await client.credentials.update(connection_id, status='disabled')
```

`update(credential_id, *, name=None, fields=None, secret_fields=None,
destination=None, status=None, scopes_loaded=None)` sends only the changes given;
at least one of `name`, `fields`, `secret_fields` or `status` is needed. Same roles
as creating at that level.

- `fields` replaces the non-secret fields whole, so include every required one.
  For a type with scopes, `scopes` among them replaces what it allows; without it
  the scopes are kept. The fields of a connection that is not active change only
  with new `secret_fields`.
- `secret_fields` sets the secret fields it names: each replaces its own, and
  every other secret field the connection holds is kept, so changing a database
  login's password keeps its read-only password and client key. An update whose
  `fields` change where the key goes (below) replaces them whole instead, so
  include every required one there. `{}` is refused, since it would change
  nothing; to remove a field, name it in `clear_secret_fields`.
- `clear_secret_fields` names held optional secret fields to remove, at least one,
  none of them also in `secret_fields`; the others are kept. A required one is
  refused: it can only be replaced. One the connection does not hold removes
  nothing.
- `status`: `'active'` or `'disabled'` (`auth_required` is the keyring's to set).
- `scopes_loaded`: beside `fields` holding `scopes`, the scopes as you read them
  before this edit. Only your removals and additions are then applied, to the
  scopes stored at the time of the write, so a scope someone else allowed in the
  meantime is kept, unless your edit removes that same scope: a removal is
  applied to whatever is stored then, even a scope removed and allowed again in
  between.

```python
row = next(c for c in await client.credentials.list() if c['id'] == connection_id)
await client.credentials.update(
    connection_id,
    fields={**row['fields'], 'scopes': [*row['scopes'], 'receipts']},
    scopes_loaded=row['scopes'],
)
```

#### Sending a new key: `destination` and `sendingTo`

A connection's key goes only where it was entered for. Two rules follow:

- An update whose `fields` change a sending field (any non-secret field but
  `scopes`) of a connection that holds a key must carry the key again in
  `secret_fields`. The refusal has `code`
  `TASK_INVALID_ARGUMENT`, `field` `'fields.<first field>'`, `fields` naming every
  one, and `requires` `'secretFields'`.
- An update that sends `secret_fields` on a type
  with sending fields must also send `destination`: those sending fields as you
  checked them, such as `{'url': 'https://...'}`. A field you leave out is read as
  its declared default. The server refuses the key when the connection would send
  it anywhere else after this update (for example, someone moved the connection
  after you read it). Without `destination` the refusal has `field`
  `'destination'` and `requires` `'destination'`; for a mismatch, `field`
  `'destination.<first field>'`, `fields` naming each, and `requires`
  `'destination'`. Nothing is written. A type with no sending fields needs no
  `destination`.

An update that carried a key answers `sendingTo`: where the key now goes, as plain
sending fields, never a secret.

```python
from rocketride.core.exceptions import CommandException

row = next(c for c in await client.credentials.list() if c['id'] == connection_id)
kind = next(t for t in await client.credentials.types() if t['type'] == row['type'])
defaults = {f['path']: f.get('default') for f in kind['fields'] if 'path' in f}
destination = {}
for name in kind.get('sendingFields', []):
    value = row['fields'].get(name)
    value = defaults.get(name) if value in (None, '') else value
    if value not in (None, ''):
        destination[name] = value

# Check every sending field is where you mean the key to go before you send it
if destination != {'url': 'https://qdrant.example.com'}:
    raise RuntimeError(f'connection points at {destination}')

try:
    updated = await client.credentials.update(connection_id, secret_fields={'apikey': new_key}, destination=destination)
    print('key goes to', updated['sendingTo'])
except CommandException as e:
    if e.requires == 'destination':
        print('the connection moved; read it again:', e.field, e.fields)
    raise
```

Echoing the stored fields back unchecked states whatever someone else last set, so
check them, as above.

### Delete

```python
await client.credentials.delete(connection_id)
```

Deletes the connection and every choice of it. Same roles as `update`. A deleted
default needs no replacing: the level's next oldest usable connection of the type
becomes its default.

## Testing a connection

```python
result = await client.credentials.test(connection_id)
# {'ok': False, 'available': False, 'message': 'Testing is not available for qdrant'}
```

The current server does not test connections: for every type it answers `ok`
`False`, `available` `False`, and a message that testing is not available. That is
not a verdict on the connection; a node reaches its provider itself, with its
connection's fields. The connection must be an active one of one of your levels.

`test(credential_id, scopes=None, node=None)`: `scopes` and `node` are for
compatibility only, and the current server ignores both. The result's `results`
and `untested` keys, and the per-target fields inside `results`, come only from
an older server that ran tests.

## Types

From `rocketride.types`: `ConnectionsContext`, `ConnectionsTeam`,
`CredentialTypeInfo`, `CredentialsOverview`, `CredentialUse`, `CredentialUsing`,
`CredentialUseOption`, `CredentialUseChoice`, `CredentialUseKind`
(`'app' | 'agent'`), `CredentialSummary`, `CredentialRecord`,
`CredentialScope` (`'user' | 'team' | 'org'`), `CredentialStatus`
(`'active' | 'disabled' | 'auth_required'`), `CredentialTestResult`,
`CredentialTargetResult`.

A refused call raises `CommandException`; see
[Error Handling](/clients/python/errors).
