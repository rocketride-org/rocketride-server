# tool_git

A RocketRide tool node that exposes local Git repository operations to an AI agent.

+## About Git

Git is a distributed version-control system for tracking changes in source files. Its
repositories preserve commit history and support local work as well as remote collaboration.

## What it does

This node gives an agent repository inspection and modification operations without requiring a
host `git` executable. Pick it when work must stay within one repository's history and working
tree; use a GitHub-style service node when the task is primarily hosting-platform operations.
It has no pipeline lanes.

## As a tool

It registers the following functions. Pipeline agents address these functions as `<node id>.<function>`, where the node id is this node's id in the pipeline (for example `tool_git_1.status` for a node with id `tool_git_1`).

| Function | Description |
| --- | --- |
| `clone` | Clones a remote repository into the request's working area. |
| `init` | Initializes a repository in the request's working area. |
| `status` | Returns working-tree and branch state. |
| `log` | Returns filtered commit history. |
| `show` | Returns one commit's metadata, patch, and statistics. |
| `diff` | Produces a working-tree, staged, or ref-to-ref diff. |
| `blame` | Returns per-line commit and author information. |
| `file_at` | Returns a file's content at a ref. |
| `write_file` | Creates or overwrites a working-tree text file. |
| `stage` | Stages a non-empty list of paths. |
| `commit` | Commits the staged index. |
| `stash` | Pushes, pops, lists, or drops stash entries. |
| `branch_list` | Lists local and optional remote branches. |
| `branch_create` | Creates a branch, optionally from a ref. |
| `checkout` | Checks out an existing local branch. |
| `branch_delete` | Deletes a branch. |
| `merge` | Merges a branch into the current branch. |
| `fetch` | Fetches a remote without merging. |
| `pull` | Fetches then fast-forwards the current branch. |
| `push` | Pushes the current or requested branch. |
| `grep` | Searches tracked content with a regular expression. |
| `ls_files` | Lists tracked files, with optional prefix and untracked files. |

All calls require an initialized repository and reject unknown arguments. `clone` requires
`url` (optional `path`, default the repository name, and `branch`); `init` takes an optional
`path` (default `repo`) and `initial_branch`. Both `path`s are relative folders inside the
request's working area; an absolute path or one leading out of it is refused, and so is a
folder that already holds a repository or any file. `init` makes a new empty repository with
no history and no remote, never a repository that was there before: the configured URL is
cloned into `repo`, so a request that used it gives `init` another `path`. A clone of a remote
with no commits yet is an empty clone, reported with `empty: true` and no `sha`. A repository
`clone` or `init` makes becomes the one every later call of the request works on. `push`
fails when the remote refuses the branch (a hook, a protected branch), with the remote's
reason, rather than reporting it pushed. `show` requires `ref`; `blame` requires `path`; `file_at`
requires both `path` and `ref`; `write_file` requires `path` and `content`; and
`commit` requires `message`. `stash` requires `op` of `push`, `pop`, `list`,
or `drop`; branch creation, checkout, deletion, and merge require their named branch
argument. `grep` requires `pattern` and bounds `max_results` to 1–10,000.

Validation, Git, and libgit2 failures return an `{error: message}` result. With
read-only mode on, every write operation is blocked; `stash` remains callable only for
`op: list`.

## Configuration

Set the repository location and safety policy before connecting this node to an agent.
Credentials are only needed when the selected remote requires them.

### Repository Path

A local path is opened in place by each request, so agent writes persist there. A URL is
cloned by each request that needs it into the request's working area (see
[The request's working tree](#the-requests-working-tree)) and deleted with it when the
request ends. Leave it blank when the agent should call `clone` or `init` itself; the agent
then clones public repositories, or repositories on the Git connection's server (see
[Authentication](#authentication)).

### Authentication Type

Choose `none` for public repositories, or **Git connection** for anything that needs a
credential: the node holds no token or key of its own (see [Agent Connections](#agent-connections)).

### Safe Mode and Read-Only Mode

Read-only mode defaults to on and blocks clone, initialization, writes, staging, commits,
mutating stash operations, branch changes, merge, fetch, pull, and push. Turn it off only
when the agent should modify the repository. Safe mode also defaults to on; it blocks force
push and force branch deletion, but does not block ordinary writes. Keep both defaults for
analysis-only agents.

## Authentication

The credentials are a **Git server** connection's: a token for HTTPS remotes, an SSH private key
for SSH remotes, or both (see [Agent Connections](#agent-connections)). Secret fields are stored
in the connection.

A repository URL with a `#` in it is refused, and so is one whose host part (between `://` and
the first `/`) is not a plain host: an optional user, a host name or an IPv6 address in
brackets, and an optional port. A `?`, `%`, `\`, whitespace, a control character or a second
`@` there is refused. A repository URL with a percent-encoded character before the path, such
as an encoded password, is refused; put the password in the connection's token instead. A
redirect to another host is refused. A remote call is refused when the installed `pygit2` does
not let the node refuse such redirects.

### Agent Connections

With **Authentication Type** set to **Git connection**, the node holds no credential of its own: the credentials
are the ones a **Git server** connection from Settings → Agent Connections holds, which the node names in its settings (yours,
your team's or the workspace's). The connection names the server's URL, `http://` or `https://` (its host, and optionally
the path every repository stays under: `https://github.com/acme` reaches acme's repositories only), a user name
(empty sends `git`) and a token for HTTPS remotes, an SSH private key (with its passphrase, if any) for SSH remotes,
or both. A connection that holds neither fails the start.

The node fetches the connection when the pipeline starts and keeps it for that caller until the pipeline ends. It
gives the user name and token to libgit2 only in libgit2's own credential call, and only for a URL on the
connection's server and port, over the same scheme (a token saved for an `https` server is never sent over `http`,
and one saved for an `http` server goes over `http` only), and under its path, segment by segment:
`https://github.com/acme-evil/...` or another organisation's repository on the same server gets nothing. A user name and password written before the host in the connection's URL are
not used: they are no part of that comparison, and are never sent. The connection keeps its URL as written, and whoever may see the connection sees it, a login in it included: put the user name and
token in the connection's own fields. A local path is opened in place, and its remotes get the credentials only
where they are on the connection.

A repository on any other server (another host, port or scheme, or another path on the same host, such as a
public dependency on `https://gitlab.com/...` or `https://github.com/other-org/...`) can still be cloned and fetched,
with no credential at all: the node sends that server neither the token nor the key, nor the login it checks
redirects with. A private repository there fails as it would for anyone without access. A push to such a server is
refused, saying that the node pushes only to the connection's server: it writes the repository's commits nowhere
the connection does not name. A remote URL in **Repository Path** on another server starts the same way, as a
clone with no credential.

The SSH key is given to libgit2, in the same credential call, only for an SSH remote (`git@host:path`,
`ssh://host/path`) on the connection's SSH host, on any port, and under the connection's path segment by segment.
The SSH host is the connection's **SSH host** field when it is set, for a server whose SSH remotes name another
host than its web address (`ssh.github.com`, `ssh.dev.azure.com`, a GitLab's own SSH name), and the URL's host
otherwise; host names compare without letter case. With `https://github.com/acme` and no SSH host,
`git@github.com:acme/tools.git` gets the key, and `git@github.com:other/tools.git` or `git@gitlab.com:acme/tools.git`
gets nothing; with SSH host `ssh.github.com`, `git@ssh.github.com:acme/tools.git` gets it and `git@github.com:...`
does not. The path under the URL's path still applies, so a server whose SSH paths differ from its web paths
(Azure DevOps' `v3/<org>/...`) needs a URL whose path they start with. The key is written to a temporary owner-only
file for the call and removed when it ends. An HTTPS remote never gets the key, and an SSH remote never gets the
token. A configured SSH repository must be on the connection's SSH host and needs a key in the connection, and a
configured HTTPS one on the connection's server needs a token, or the start is refused. An SSH server always asks
for a key, so a configured SSH repository elsewhere cannot work and is refused at start.

A redirect to another host is refused. A redirect to another path on the same host is one libgit2
would follow with the token it already holds, so before each clone, fetch or push of a repository on the
connection's server the node asks that server itself, with the connection's login and redirects off, for the repository's discovery request
(`/info/refs?service=...`): a redirect off the connection's path refuses the call before libgit2 runs, and a server
that cannot be asked refuses it too. A server that answered that request and libgit2's own differently could still
redirect libgit2; it would be the connection's own server, the one the token is for. A Git server on a private
network works the same way: the credentials go to the connection's host name and nowhere else. Authentication Type
`none` holds no credential and asks for no connection; any other value fails the start.

## Notes

### The request's working tree

A clone (of the configured URL, or the agent's `clone`) and a new repository (`init`) are the
request's working area: they live in a temporary folder of that request's own on the engine
that serves it, are used by that request's tool calls only, and are deleted when the request
ends, whether it completed, failed or was cancelled; every repository the request opened is
released first, so no open file of it stops the folder from being deleted. A clone on one engine's disk cannot be
reached from another request or another engine, so nothing of it is kept: callers never see
each other's working trees, and each request of the same caller starts afresh, cloning the
configured URL again when a tool first needs it. **The agent pushes what it wants to keep**;
commits and files left unpushed are gone when the request ends. Only a clone has a remote to
push to: a repository `init` made has none, and no tool adds one, so its work cannot be kept. A configured local path is
not a working area: it is opened in place and never deleted. No setting controls this
lifetime: it is always one request.

### Write boundaries

`write_file` and `stage` reject traversal and `.git` paths, `.git` in any letter case
(`.GIT/config`, `.Git/HEAD`) included, on every platform and filesystem, case-sensitive ones too, but a local configured
repository is otherwise writable once read-only mode is disabled. Use a temporary clone or a
sandboxed working copy when an agent should not alter the original checkout.

### Merge safety

`merge` first checks whether the requested branch is already incorporated into the current
branch; that read-only check succeeds even when the repository contains local changes. If the
merge would change the repository, the index and working tree must be clean — no staged,
unstaged, or untracked changes — so commit, stash, or remove them before retrying. When a
merge starts from a clean repository and encounters conflicts, the node aborts it and restores
the index and working tree to the original `HEAD`; because the clean-worktree check runs
before the merge begins, conflict cleanup cannot discard pre-existing local work.

## Upstream docs

- [Git documentation](https://git-scm.com/doc)

<!-- Legacy pre-schema prose retained below only while the generated documentation is preserved. -->

### What it does

Gives an agent safe, full-featured access to a git repository. The agent can open an
existing local repository, clone a remote one, or initialize a fresh one, then work with
the complete toolset: status and logs, diffs, staging and commits, branches, remotes, and
history search.

Uses **pygit2 / libgit2**: the libgit2 native library is bundled inside the pygit2 wheel,
so no host `git` binary is required on the machine running the engine.

Write operations are guarded by two toggles, **both on by default**: **read-only mode**
blocks all writes, and **safe mode** blocks force-push and force branch deletion. A
freshly added node can only inspect a repository until you turn read-only mode off.

---

### Configuration


| Field | Type | Description |
|---|---|---|
| `repoPath` | string | Default empty. Local path to an existing repository, or a remote URL (https://, git@, ssh://). A remote URL is cloned by each request that needs it into a temporary folder of the request's own and deleted when the request ends. Leave blank to let the agent call clone or init, which work in the same per-request folder. |
| `authType` | string | Default "none". How to authenticate with remote repositories: `none`, or `connection` (a Git server connection's token and SSH key). |
| `safeMode` | boolean | Default true. Block destructive operations: force-push and force branch deletion. Normal branch deletion is allowed only when the branch is fully merged into HEAD; deleting an unmerged branch requires force=true (which is blocked in safe mode). Recommended for agent use. |
| `readOnlyMode` | boolean | Default true. Block ALL write operations (clone, init, write_file, stage, commit, stash push/pop/drop, branch create/delete, checkout, merge, fetch, pull, push). Read-only tools (status, log, show, diff, blame, file_at, branch_list, grep, ls_files, stash list) remain available. Strictly stronger than Safe Mode. Recommended when the agent only needs to inspect a repository. |


### repoPath: local path vs remote URL

`repoPath` is interpreted differently depending on its value:

| Value | Behaviour |
|-------|-----------|
| **Remote URL** (`https://`, `http://`, `git://`, `git@`, `ssh://`) | Each request that needs the repository clones it into a temporary folder of its own, deleted when the request ends. Use this for read-only analysis or ephemeral write workflows, and push what you want to keep. |
| **Local path** | The existing directory is opened in place. No copy is made. Changes made by the agent persist on disk. |
| **Empty** | No repository is opened. The agent must call `clone` or `init` as its first action in each request. |

A remote URL holds no login: `https://user:token@host/...` fails to start, and so does an SSH URL with a password. An SSH user name alone (`git@github.com:...`) is fine. A private repository takes a Git connection (see **Authentication**).

> **Note:** when using a remote URL with write operations (`push`), choose a Git connection that holds a credential for it, since the cloned temp repo retains the remote `origin` from the URL.

---

### Available tools

### Repository


| Tool | Description |
|---|---|---|
| `clone` | Clone a remote git repository into this request's working area. Returns clone summary including the checked-out branch and HEAD SHA (`empty: true` and no SHA for a remote with no commits yet). The clone is deleted when the request ends. |
| `init` | Initialise a new empty git repository, with no history and no remote, in this request's working area; a folder that already holds a repository or any file is refused. It is deleted when the request ends. |
| `status` | Return the working-tree status: current branch, staged files, unstaged modifications, and untracked files. |
| `log` | Return commit history. Supports filtering by branch, file path, author name, and date range. |
| `show` | Show full details of a single commit: metadata, diff patch, and file-change statistics. |
| `diff` | Produce a unified diff. Can diff working tree vs HEAD, two refs, or the staged index vs HEAD. |
| `blame` | Return per-line blame for a file: which commit and author last modified each line. |
| `file_at` | Return the raw content of a file at a specific commit or ref. |
| `write_file` | Write text content to a file in the working tree (creates or overwrites). Call stage then commit after writing to save the change. |
| `stage` | Stage files for the next commit (equivalent to git add). Deleted files are removed from the index. |
| `commit` | Create a commit from the current staged index. |
| `stash` | Manage the git stash. Operations: push, pop, list, drop. |
| `branch_list` | List local branches, and optionally remote-tracking branches. |
| `branch_create` | Create a new branch, optionally from a specific ref. |
| `checkout` | Check out an existing local branch. |
| `branch_delete` | Delete a branch. Normal deletion is always allowed. Force deletion (force=true) is blocked when safeMode=true. |
| `merge` | Merge a branch into the current branch. A merge that would change the repository requires a clean working tree. Fast-forwards if possible, otherwise creates a merge commit. Raises on conflicts. |
| `fetch` | Fetch updates from a remote without merging. |
| `pull` | Fetch from a remote and fast-forward merge the current branch. |
| `push` | Push the current (or specified) branch to a remote. Force-push is blocked unless safeMode=false. A branch the remote refuses (a hook, a protected branch) fails the call with the remote's reason. |
| `grep` | Search tracked file contents for a regex pattern. Returns file, line number, and matching line for each hit. Capped at max_results hits to keep responses bounded. |
| `ls_files` | List all tracked files in the repository, optionally filtered by path prefix. |


### Status & info

| Tool        | Description                                              |
|-------------|----------------------------------------------------------|
| `status` | Working-tree status: staged, unstaged, untracked files  |
| `log`    | Commit history with optional filters                    |
| `show`   | Full details + diff for a single commit                 |

### Diff & inspection

| Tool              | Description                                                        |
|-------------------|--------------------------------------------------------------------|
| `diff`        | Unified diff (working tree, two refs, or staged)                   |
| `blame`       | Per-line blame for a file                                          |
| `file_at`     | File content at a specific commit or ref                           |

### Working tree & commits

| Tool          | Description                         |
|---------------|-------------------------------------|
| `write_file` | Write text content to a file in the working tree (creates or overwrites) |
| `stage`   | Stage files (git add)               |
| `commit`  | Create a commit from staged index   |
| `stash`   | Push / pop / list / drop stash      |

### Branches

| Tool                | Description                          |
|---------------------|--------------------------------------|
| `branch_list`   | List local (and/or remote) branches  |
| `branch_create` | Create a branch from any ref         |
| `checkout`      | Check out an existing branch         |
| `branch_delete` | Delete a branch                      |
| `merge`         | Merge a branch into the current one  |

### Remote

| Tool        | Description                                 |
|-------------|---------------------------------------------|
| `fetch` | Fetch from a remote                         |
| `pull`  | Fetch + fast-forward merge                  |
| `push`  | Push to a remote (force-push blocked in safe mode) |

### Search

| Tool           | Description                                        |
|----------------|----------------------------------------------------|
| `grep`     | Regex search across tracked file contents          |
| `ls_files` | List tracked (and optionally untracked) files      |

---

### Safe mode

When `safeMode` is `true` (the default), the following operations raise an error instead of executing:

- **force push**: `push` with `force: true`
- **force branch deletion**: `branch_delete` with `force: true`

Normal branch deletion (`force: false`) is not gated by safe mode, but it only succeeds
when the branch is fully merged into `HEAD`; deleting an unmerged branch requires
`force: true`, which safe mode blocks. In practice, an unmerged branch cannot be deleted
while safe mode is on.

Set `safeMode: false` in the node config to allow force operations.

### Security note: write scope

Safe mode does **not** restrict file writes. Anything outside the `.git/` directory is fair game for `write_file`, including `.gitignore`, CI configs, build scripts, source files, and lockfiles. Path traversal (`../`) and writes inside `.git/` are blocked, but otherwise the agent has full read/write access to the working tree.

When pointing the node at a real repository (rather than a remote URL that auto-clones into a temp directory), treat the agent as a human contributor with commit rights to that tree. If you need stricter scoping, run the agent against a temp clone or a sandboxed working copy.

---

### Read-only mode

When `readOnlyMode` is `true` (the default), every mutating tool is blocked at dispatch and returns a JSON error. This is strictly stronger than `safeMode` and is the recommended setting when the agent only needs to inspect a repository.

Blocked tools: `clone`, `init`, `write_file`, `stage`, `commit`, `stash` (op `push` / `pop` / `drop`), `branch_create`, `checkout`, `branch_delete`, `merge`, `fetch`, `pull`, `push`.

Always allowed: `status`, `log`, `show`, `diff`, `blame`, `file_at`, `branch_list`, `grep`, `ls_files`, and `stash` with `op: "list"`.

Set `readOnlyMode: false` in the node config to allow write operations (subject to `safeMode`).

---

### Merge safety

`merge` first checks whether the requested branch is already incorporated into the current
branch. That read-only check succeeds even when the repository contains local changes. If the
merge would change the repository, the index and working tree must be clean: no staged,
unstaged, or untracked changes. Commit, stash, or remove those changes before retrying.

When a merge starts from a clean repository and encounters conflicts, the node aborts it and
restores the index and working tree to the original `HEAD`. Because the clean-worktree check
runs before the merge begins, conflict cleanup cannot discard pre-existing local work.

---

### Authentication

Set `authType: connection` and name a **Git server** connection: its user name (e.g. `"git"`
for GitHub/GitLab) and token (personal access token or app password) for HTTPS remotes, its
PEM-encoded private key and passphrase for SSH remotes. The key content is written to a
temporary owner-only file during remote operations and deleted immediately after.

---

### Running the tests

```bash
# Unit tests only (no git binary or real repo needed)
pytest nodes/test/tool_git/test_tools.py -v

# Integration tests against a real local repository
export GIT_TEST_REPO_PATH=/path/to/any/local/git/repo
pytest nodes/test/tool_git/test_tools.py -v
```

---

-->

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `repoPath` | `string` | **Repository Path**<br/>Local path to an existing repository, opened in place, or a remote URL (https://, git@, ssh://). A remote URL is cloned by each request that needs it into a temporary folder of the request's own, deleted when the request ends: the agent pushes what it wants to keep. Leave blank to let the agent call clone or init, which work in the same per-request folder. A remote URL holds no token or password (an SSH user such as git@ is fine): a private repository takes a Git connection (Authentication Type). | `""` |
| `authType` | `string (selector)` | **Authentication Type**<br/>How to authenticate with remote repositories. With a Git connection the credentials are the connection's (Settings > Agent Connections): the user name and token, given only to repositories on its server and port, over its scheme (http or https), under its path; the SSH key, given only to SSH remotes on its SSH host under its path. A repository on another server is cloned and fetched with no credential, and never pushed to.<br/>One of: `none`, `connection` | `"none"` |
| `safeMode` | `boolean` | **Safe Mode**<br/>Block destructive operations: force-push and force branch deletion. Normal branch deletion is allowed only when the branch is fully merged into HEAD; deleting an unmerged branch requires force=true (which is blocked in safe mode). Recommended for agent use. | `true` |
| `readOnlyMode` | `boolean` | **Read-Only Mode**<br/>Block ALL write operations (clone, init, write_file, stage, commit, stash push/pop/drop, branch create/delete, checkout, merge, fetch, pull, push). Read-only tools (status, log, show, diff, blame, file_at, branch_list, grep, ls_files, stash list) remain available. Strictly stronger than Safe Mode. Recommended when the agent only needs to inspect a repository. | `true` |

## Dependencies

- `pygit2` `>=1.19.2`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_git)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
