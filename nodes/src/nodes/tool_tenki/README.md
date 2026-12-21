# tool_tenki

A RocketRide tool node that gives an agent a disposable Linux virtual machine on
[Luxor Agent Cloud](https://luxor.ai) (formerly Tenki Cloud) to run commands and code in, edit
files, and work in a git repository.

## What it does

Gives each caller a Luxor Sandbox microVM of their own, created on their first tool call and used
by every call after it, in that request and their later ones, so files and installed packages carry
over. Pick it over `tool_python` when the work needs a real operating system, and over
`tool_daytona` when the machine should keep its state, memory included, through pauses. The node
puts no credentials inside the VM.

## Example pipelines

**Write a script and run it in a sandbox**

`chat → agent_rocketride (+ tool_tenki) → response_answers`

<div align="center">

![The tool_tenki node wired to the RocketRide Wave agent on the canvas, alongside an Anthropic LLM and internal memory](example.png)

[![Download example.pipe](https://img.shields.io/badge/example.pipe-Download-41b6e6?style=for-the-badge)](example.pipe)

</div>

## As a tool

An agent calls these as `<node id>.<function>`, for example `tool_tenki_1.run_command`.
**Tool groups** chooses the published groups; empty publishes all three.

| Group | Function | What it does |
|---|---|---|
| `execution` | `run_command` | Run a shell command. |
| `execution` | `run_code` | Run a `python` or `javascript` snippet. |
| `filesystem` | `write_file` | Write a UTF-8 text file of up to 4,000,000 bytes. |
| `filesystem` | `edit_file` | Replace one exact, unique piece of text. |
| `filesystem` | `read_file` | Read a text file of up to 4,000,000 bytes. |
| `filesystem` | `list_files` | List a directory. |
| `filesystem` | `make_directory` | Create a directory and its parents. |
| `filesystem` | `delete_path` | Delete a file or directory. |
| `git` | `git_clone` | Clone a public repository, or a private one under the prefix. |
| `git` | `git_checkout` | Check out a branch, tag or commit. |
| `git` | `git_diff` | Show a diff. |
| `git` | `git_log` | Show commit history. |

Results flag `timed_out`, `truncated`, and any session change: `created`, `resumed`, `replaced`
(earlier files gone) or `ended`.

## Configuration

Only **API Key** is required; the generated Schema table lists every field and default. The
fields below need judgement.

### Max Duration (minutes) and Pause Retention (hours)

Together they are the lifetime of a caller's session (see [The caller's session](#the-callers-session)).
**Max Duration** (default 60) is how long it runs, billing compute, before Luxor pauses it; nothing
else stops a session its caller stopped using, since Luxor has no idle timeout. **Pause Retention**
(default 24) is how long Luxor keeps it paused, memory and files, before discarding it. A caller's
request within that time resumes it, which can take a minute; after it, their next request starts a
new, empty session.

### Allowed outbound domains

Restricts outbound traffic to the listed hostnames, on any port; empty leaves it open. List only
what the work needs, such as `pypi.org` and `files.pythonhosted.org` for pip: every listed host can
receive data. Entries are hostnames of at most 253 characters with at most one leading `*.`; anything
else, an IP address in any form (`10.0.0.5`, `127.1`, `0x7f000001`) included, is refused when the pipeline is validated,
published or started, so it never reaches a call.

### Secret policies

Names of [Luxor request policies](https://luxor.ai/docs/secrets/request-policies) to attach.
Sandbox code puts a placeholder such as `secrets://GITHUB_TOKEN` in an HTTPS request, and Luxor
substitutes the value outside the VM, only where a policy allows. Policies require **Allowed
outbound domains** and a key with Secrets access. Tell the agent which placeholders it may use.
A policy cannot protect the value from an allowed destination, which receives it and can return it
([Luxor: troubleshooting](https://luxor.ai/docs/sandbox/secrets#troubleshooting)).

### Private repositories: URL prefix / Private repositories: Luxor secret

Name a Luxor secret holding the HTTP Basic credential: the base64 of the whole string
`x-access-token:<token>`, where `<token>` is a read-only GitHub token. Narrow the prefix to what
its policy covers, such as `https://github.com/acme/`. The policy needs `GET` and `POST` rules for
that path and the `Authorization` header. `git_clone` then sends the placeholder for URLs under
the prefix only. Keep the token read-only: a push matches the `POST` rule. `git_clone` refuses
URLs carrying credentials, a query string or a fragment, because git stores the URL in
`.git/config`. A prefix that is not an `https://` URL on a hostname (an IP address, a port, a
login, a query, a fragment, or a `.` or `..` path part) is refused when the pipeline is validated,
published or started, whether or not a secret is named yet.

### Sandbox gateway URL

Leave it blank: the node derives Luxor's sandbox gateway from **API URL** the way Luxor's SDK does,
such as `wss://sandbox-gateway.luxor.ai` for `https://api.luxor.ai`. Set a `wss://` (or `ws://`)
URL only for a gateway of your own. This field replaces the `LUXORAI_SANDBOX_GATEWAY_URL` and
`TENKI_SANDBOX_GATEWAY_URL` environment variables, which the node no longer reads: a pipeline
that relied on one sets its value here. A value that is not a `ws://` or `wss://` URL with a host
is warned about when the node is saved and when the pipeline starts. With luxor-ai 1.5.2 the SDK
dials the gateway only for SSH, which the node does not open.

## Authentication

Create a Luxor workspace API key (`lx_...`) in the Luxor dashboard
([Luxor: API keys](https://luxor.ai/docs/account/api-keys)), and set it as **API Key**, or leave
**API Key** empty and use a Luxor Sandbox connection (below). It never enters the VM. A Tenki key
(`tk_...`) still works until 2027-01-01, when Luxor retires the Tenki names
([Luxor: migrate to Luxor](https://luxor.ai/docs/migrate-to-luxor)); the node warns about one until
it is replaced. An **API URL** of `https://api.tenki.cloud` is read as `https://api.luxor.ai`, the
same service, so a deployed pipeline keeps working past that date once its key is a Luxor key.
Secret policies also need **Allow Secrets access**, chosen when the key is created
([Luxor: access permissions](https://luxor.ai/docs/secrets/manage-secrets#access-permissions)).
That access can change every secret and policy in the workspace, so give the node its own key.

### Agent Connections

With **API Key** empty, the node holds no key of its own: it uses the one a **Luxor Sandbox**
connection holds (Settings > Agent Connections > Add connection > Luxor Sandbox, then choose it
for the node, for yourself, your team or the workspace). The connection holds the API key and,
optionally, an **API URL** (empty is Luxor's public API, `https://api.luxor.ai`) and a
**Sandbox gateway URL** (empty is the one derived from the API URL). The node fetches the
connection when the pipeline starts and keeps its client until the pipeline ends; the key goes
only to the connection's API URL and gateway. On a connection those addresses are the
connection's: an **API URL** set on the node (other than Luxor's public API) or a **Sandbox
gateway URL** set on the node fails the start saying so. A pipeline whose node has neither a key
nor a connection fails to start with a sentence naming what to do. Every pipeline saved with a
key runs exactly as before and asks for no connection.

## Notes

### The caller's session

The session is the caller's working area: no other caller of the pipeline ever sees it. The node
keeps its id in the caller's node state (key `tool_tenki.session.<digest of the account and session
settings>`), so all of the caller's requests, in any pipeline with the same Luxor settings, reach
the same VM. Each request reconnects to it by that id, resumes it when Luxor paused it, creates a
new one when Luxor no longer has it, and holds the handle only for that request; ending the request
releases the handle and leaves the VM to the caller. The saved id is kept for one running stretch
plus the pause retention, at most seven days, and every request that uses the session, and every
resume of it, starts that time again. Two first requests of one caller that start together may each
create a session; the one saved first is kept and the other closed at once.

Nothing tells the node that a caller has left: **Max Duration** pauses an unused session and
**Pause Retention** discards it. A session whose saved id has expired (after seven days unused, when
the pause retention is longer) is no longer reached by the node and is left to Luxor's limits.

### Limits

> **Note:** these limits apply to every pipeline.
>
> - Output beyond 8 MiB is dropped and the command is stopped.
> - A process under `sudo` or with a cleared environment escapes that stop and runs until
>   **Execution Timeout**.
> - A session paused and resumed from outside the node can leave it unreachable for the rest of
>   the request.
> - Two requests of one caller that edit the same file take turns on a lock, and every file call
>   ends inside the lock's lease. A write Luxor accepts inside the lease but applies after it can
>   still land over the next request's edit: Luxor has no conditional write to refuse it.
> - Secret injection needs an image with Luxor's managed HTTPS trust.
> - IP addresses and ranges are refused in **Allowed outbound domains** and in the private
>   repositories' URL prefix: the egress filter matches hostnames only.
> - **Tool groups** are not a security boundary.

## Upstream docs

- [Luxor Sandbox: sessions](https://luxor.ai/docs/sandbox/sessions)
- [Luxor Sandbox: secrets](https://luxor.ai/docs/sandbox/secrets)
- [Luxor: pricing](https://luxor.ai/docs/pricing)
- [Luxor: changelog](https://luxor.ai/docs/changelog)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `tenki.allow_domains` | `array` | **Allowed outbound domains**<br/>Restricts the sandbox's outbound traffic to these hostnames, such as pypi.org, on any port; one leading *. wildcard is accepted. Leave empty for open outbound access to any host and port. List every host the agent's work needs (pip needs pypi.org and files.pythonhosted.org, for example), and no more: a listed host is somewhere data can be sent. An entry Luxor would refuse (a URL, a port, an underscore) stops the pipeline at startup. | `[]` |
| `tenki.apikey` | `string` | **API Key**<br/>Luxor workspace API key (starts with lx_), from the API Keys screen in the Luxor dashboard. A Tenki key (tk_) still works until 2027-01-01. Leave it empty to use a Luxor Sandbox connection (Settings > Agent Connections) instead. | `""` |
| `tenki.base_url` | `string` | **API URL**<br/>Luxor Sandbox API endpoint. The default is Luxor's public endpoint. https://api.tenki.cloud is read as https://api.luxor.ai; another tenki.cloud endpoint still works until 2027-01-01. | `"https://api.luxor.ai"` |
| `tenki.cpu_cores` | `integer` | **CPU Cores**<br/>Virtual CPUs for the sandbox VM, 1 to 16. 0 leaves it to Luxor: 2, or what the Image sets. | `0` |
| `tenki.disk_size_gb` | `integer` | **Disk Size (GB)**<br/>Root disk size, 5 to 100 GB. 0 leaves it to Luxor: 5, or the Image's own disk. Luxor recommends 20 for agents that clone repositories and install dependencies. | `0` |
| `tenki.exec_timeout_secs` | `integer` | **Execution Timeout (seconds)**<br/>Max seconds a single run_command/run_code call may take. | `120` |
| `tenki.gateway_url` | `string` | **Sandbox gateway URL**<br/>Luxor's sandbox gateway, a wss:// (or ws://) URL. Leave blank to derive it from the API URL as Luxor's SDK does, such as wss://sandbox-gateway.luxor.ai for https://api.luxor.ai. Set it only for a gateway of your own: it is where the LUXORAI_SANDBOX_GATEWAY_URL and TENKI_SANDBOX_GATEWAY_URL environment variables used to point, which the node no longer reads. | `""` |
| `tenki.git_auth_secret` | `string` | **Private repositories: Luxor secret**<br/>Name of the Luxor secret holding the HTTP Basic credential for the repositories under the prefix above: for GitHub, the base64 of the whole string x-access-token:<token>, where <token> is a read-only token for those repositories (see the README). Only the name is set here; the value stays in Luxor, which adds it outside the VM. Requires Secret policies and Allowed outbound domains. Leave empty to clone public repositories only. | `""` |
| `tenki.git_auth_url` | `string` | **Private repositories: URL prefix**<br/>git_clone clones the private repositories under this https prefix, such as https://github.com/acme/, with the Luxor secret named below as their credential; clones of anything else are sent with no credential, as before. Only used when a secret is named. Make an attached secret policy cover the same URLs: a clone under the prefix that no policy covers is refused by Luxor (403 secret_injection_denied), public repositories included. The host must be in Allowed outbound domains. | `"https://github.com/"` |
| `tenki.image` | `string` | **Image**<br/>Registry image to start the sandbox from, such as a template build like myworkspace/my-node-env. Leave empty for Luxor's base image. | `""` |
| `tenki.label` | `string` | **Label**<br/>A name for this node instance, put into its sessions' names (rocketride-tool-tenki-<label>-<suffix>) and metadata (label). With several Luxor Sandbox nodes in one pipeline, this is what tells their sessions apart in the Luxor dashboard or in anything that lists them. 1 to 32 lowercase letters, digits or -, starting with a letter or digit; a value outside that stops the pipeline at startup. Leave empty for none. | `""` |
| `tenki.max_duration_minutes` | `integer` | **Max Duration (minutes)**<br/>How long a caller's session may run before Luxor pauses it, set when the session is created, and the only thing that stops a session its caller stopped using from billing compute: Luxor has no idle timeout and nothing tells the node a caller has left. A paused session keeps its files and memory, and the caller's next tool call resumes it for another period of the same length, so this limits one stretch of running, not total spend. A pause cuts off any command still running, so keep it longer than the Execution Timeout. | `60` |
| `tenki.max_output_chars` | `integer` | **Max Output (characters)**<br/>Output longer than this is truncated before being returned to the agent. | `50000` |
| `tenki.memory_mb` | `integer` | **Memory (MB)**<br/>Memory for the sandbox VM, 512 to 65536 MB; an odd number is rounded down, since Luxor requires an even one. 0 leaves it to Luxor: 4096, or what the Image sets. | `0` |
| `tenki.pause_retention_hours` | `integer` | **Pause Retention (hours)**<br/>How long Luxor keeps a caller's paused session, memory and files, before discarding them. The node keeps the session's id for the caller for one running stretch plus this after their last request, but never more than seven days: the caller's request within that time resumes the session where it left off, and after it their next request starts a new, empty session. A retention near or above seven days is cut short by that cap, and a paused session the node no longer reaches stays on Luxor until this time ends. Luxor's own default is seven days; a session its caller left behind should not hold its code that long. | `24` |
| `tenki.secret_policies` | `array` | **Secret policies**<br/>Names of Luxor request policies to attach, for transparent secret injection. Code in the sandbox uses a placeholder such as secrets://GITHUB_BASIC, and Luxor puts the real value, outside the VM, only into requests a policy allows; a service a policy allows can still send the credential back in its response. For private repositories, name the secret under Private repositories below; git_clone then sends Authorization: Basic secrets://NAME (see the README). Create the secrets and policies in Luxor first; the API key needs Secrets access. Requires Allowed outbound domains: a pipeline with policies and no allowlist does not start. Leave empty to attach none. | `[]` |
| `tenki.toolGroups` | `array` | **Tool groups**<br/>Which groups of Luxor Sandbox tools this node publishes to the agent: <b>execution</b> (run commands and code), <b>filesystem</b> (write, edit, read and list files, make directories, and delete files or directories) and <b>git</b> (clone, check out, diff and log). <b>Leave this empty to publish all three</b> (12 tools). Naming groups publishes only those (this narrows what the agent is offered; it is not a security boundary, since git can run a command the agent configures inside the VM), and a value that names only unknown groups stops the pipeline at startup. | `[]` |

## Dependencies

- `luxor-ai` `==1.5.2`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_tenki)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
