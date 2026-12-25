---
title: Security
description: An overview of how RocketRide handles credentials, network exposure, and authentication across its components.
---

# Security

An overview of how RocketRide handles credentials, network exposure, and
authentication across its components.

## Credential isolation

API keys, tokens, passwords and sign-in grants are not part of the pipeline
definition. Each is a field of a **connection**, added in Settings > Agent
Connections (in the RocketRide VS Code extension, or in the RocketRide web app,
which a local engine serves at its own address, such as
`http://localhost:5565/`) and sealed in the server's keyring. A node that takes
one names its connection in its config; in the pipeline file, the node holds the
name and no key:

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_openai",
  "config": {
    "connection": "OpenAI",
    "model": "gpt-6.2-sol"
  }
}
```

- A connection resolves **per node**: a node gets only the connection it names,
  and no connection grants access to more than one provider.
- The name is looked up for the person who runs the pipeline: their own
  connection, else their home team's, else the workspace's. A person from another
  organization never uses yours.
- A connection allows only what it lists (which models, collections or
  databases), and the node refuses anything else, a value passed with a request
  included.
- A database connection hands the node its write login only when its **May
  write** field is on.
- No call to the server returns a secret.

A node's own settings never hold a key, and a pipeline that holds one in a node
setting is refused. See [Agent Connections](/concepts/how-agents-run#agent-connections).
A `${...}` placeholder in a pipeline is never filled in from an environment
at run time: it is text like any other in its setting (see the placeholder rule under
[Pipeline process isolation](#pipeline-process-isolation)). See [Best Practices: Credential management](/guides/best-practices#credential-management).

### Output and log credential masking

Credential values (at least **8 characters** long) handed to nodes on a control
are registered in a per-control scrub registry and masked as `***` in pipeline
answers, streamed node-to-UI messages, live events, status snapshots, and
run-log reads (in stored run-log segments, registered values are sealed in place
rather than written in clear; if the run-log key cannot be read, the writer
stores a masked copy instead of sealing the value, and replay cannot recover
it). Credentials shorter than 8 characters are not
registered for masking and may appear in clear text if output by a node.
Run-log sealing applies only to new records written from this version on and
does not retroactively mask older records: records written before sealing carry
no seal stamp and are served as stored.

Each control keeps at most **256** distinct credential fetch groups
(`MAX_GROUPS_PER_CONTROL = 256`), evicted least-recently-used (LRU): re-fetching
an identical value set refreshes its position, while exceeding 256 distinct
fetches on one control — for example by rotating credentials and rebuilding
`IGlobal`s more than 256 times on a long-lived control, or serving more than 256
distinct callers' credentials on one shared deployed control — evicts the oldest
group. Once a group is evicted, its values are no longer masked in subsequent
events or status snapshots and are no longer sealed when written to the run log.

## Pipeline process isolation

Each running pipeline is a separate engine process (a task). A task does not
inherit the engine's full environment, only an allowlist:

- process basics: `PATH`, `HOME`, locale, TLS and proxy settings
- interpreter, package-tooling, and ML runtime prefixes (`PYTHON*`, `UV_*`,
  `PIP_*`, `VIRTUAL_ENV*`, `LC_*`, `XDG_*`, `HF_*`, `HUGGINGFACE_*`,
  `TRANSFORMERS_*`, `TOKENIZERS_*`, `TORCH_*`, `PYTORCH_*`, `CUDA_*`,
  `NVIDIA_*`, `OMP_*`, `MKL_*`, `OPENBLAS_*`, `TIKTOKEN_*`, `NLTK_*`), except
  the four Hugging Face token names (`HF_TOKEN`, `HUGGING_FACE_HUB_TOKEN`,
  `HUGGINGFACE_HUB_TOKEN`, `HF_API_TOKEN`), which pass only when you opt them
  in with `RR_SUBPROCESS_ENV`. On a self-hosted engine, the secret-name filter
  below does not run, so any other variable matching one of these prefixes
  (such as `NVIDIA_API_KEY`, `HUGGINGFACE_API_KEY`, `HF_AUTH_TOKEN`,
  `UV_PUBLISH_TOKEN`, `UV_INDEX_<NAME>_PASSWORD`, or `PIP_PASSWD`) passes to
  built-in (non-published-node) tasks without opt-in, except host-specific path,
  cache, and `uv` runtime variables (such as `HF_HOME`, `UV_NO_CACHE`, and
  `UV_LINK_MODE`) that the Docker and Kubernetes launchers strip so containers
  and pods use their own image or runtime values
  — tasks running a published node use exact-name filtering as described below
  — keep sensitive variables out of the engine's environment if tasks should
  not read them
- what nodes and the task itself use directly: `RR_CORS_ORIGINS`,
  `RR_PROC_PRIVATE`, `RR_TRUSTED_MODEL_CODE`, `RR_DUMPABLE`, `RR_MOCK` (test
  servers only), `RR_POOL_STARTUP_BILLED`, the operator's outbound proxy and
  CA file for the nodes' own calls, `RR_OUTBOUND_PROXY` (with its user name
  and password, when it has them) and `RR_OUTBOUND_CA_FILE`, and
  the engine's crash-reporting overrides on Linux, `RR_CRASHPAD_HANDLER` and
  `RR_CRASHDB_DIR`. Provider variables outside those prefixes (such as
  `OPENAI_API_KEY`) are not on the list: on a self-hosted engine they reach a
  task only when the operator names them in `RR_SUBPROCESS_ENV`.

No `ROCKETRIDE_` variable reaches a task, on any engine, whatever
`RR_SUBPROCESS_ENV` names (a bare `*` included). `ROCKETRIDE_` is the clients'
namespace: the address and key an SDK, the CLI or the extension reads, and
values a client may write (a request's `env`, the account's environment).
Those values do not reach a pipeline either: nothing fills a `${...}`
placeholder (the placeholder rule below), and a pipeline may not read the
engine's environment itself (the `$ENV[...]` rule below). A node's value is
its connection, or what its setting holds. A program a
node starts (a stdio MCP server, say) gets no `ROCKETRIDE_` variable from the
engine either; one it needs goes in that node's own environment setting. The
engine's own settings are `RR_` names, which a task does not get unless listed
above. The server gives a task no credential or DSN for its managed databases:
the three RocketRide database nodes reach their database through the server's
doors, and the server runs every statement.

  Separately from what a task's environment holds, the built-in nodes never
  read it for a credential: a node takes its key from the connection it names.
  The object store and its secret, the engine's address, its API key and the
  fetch-URL signing key stay in the engine: a task's files and state go
  through it.

Pipeline code can read everything on that list. Any other engine setting stays
in the engine.

A task that runs a node someone published (see
[Publishing a node](https://github.com/rocketride-org/rocketride-server/tree/develop/docs/development/nodes#publishing-a-node)) gets only the
exact names on that list: no prefix passes, the `RR_SUBPROCESS_ENV` ones
included. It runs under whichever runtime the operator chose with `--runtime`
(a subprocess, a container, or a pod); under `--runtime=spawn` it runs on the
server's host, so a server that runs nodes from developers it does not trust
should use `--runtime=docker` or `--runtime=k8s`.

No `AWS_*` variable reaches a task by default: the engine's AWS identity
(boto3's environment chain: keys, profile, web-identity role, container
credentials) is the engine's, not a pipeline's. On a self-hosted engine you
can opt names in with `RR_SUBPROCESS_ENV` (`AWS_REGION`, or `AWS_*`).
These rules, and the stricter ones below, are what the engine passes: under
`--runtime=k8s` the cluster can add variables of its own to a task's pod (see
[Tasks in containers](/operate/self-hosting/task-containers#what-the-cluster-needs)).

A hosted engine is stricter, whatever `RR_SUBPROCESS_ENV` says (self-hosted
engines, including `--runtime=spawn`, do not apply these extra rules):

- no `AWS_*`, `GOOGLE_*`, `AZURE_*`, `CLOUDSDK_*`, `GCE_*` or `KUBERNETES_*`
  variable passes, nor `MSI_ENDPOINT`, `MSI_SECRET`, `IDENTITY_ENDPOINT`,
  `IDENTITY_HEADER`, the Hugging Face tokens, `HF_TOKEN_PATH`, or the pip and
  uv configuration files `PIP_CONFIG_FILE` and `UV_CONFIG_FILE`. An
  `RR_SUBPROCESS_ENV` entry naming one of them exactly is not an error: the
  task simply does not get it. The task gets
  `HF_HUB_DISABLE_IMPLICIT_TOKEN=1`, so the Hugging Face library attaches no
  token it finds by itself to its downloads
- the engine's home does not pass: none of its `HOME`, `USERPROFILE`,
  `HOMEDRIVE`, `HOMEPATH`, `APPDATA`, `LOCALAPPDATA` or `XDG_*` values, by
  default or by any `RR_SUBPROCESS_ENV` entry. Each engine launch under
  `--runtime=spawn` gets a fresh, empty home folder of its own in the system
  temp folder instead, with `HOME`, `USERPROFILE`, `XDG_CONFIG_HOME`,
  `XDG_DATA_HOME`, `XDG_CACHE_HOME` and `XDG_STATE_HOME` (and on Windows
  `APPDATA`, `LOCALAPPDATA`, `HOMEDRIVE` and `HOMEPATH`) pointing into it, and
  `TMPDIR`, `TMP` and `TEMP` naming a `tmp` folder inside it, on every
  platform, so a temporary file the task makes is its own, not beside other
  launches' in the engine's temporary folder; being inside the home, the
  `tmp` folder and what the task wrote there go with it in both removals
  below. When the launch ends the
  engine tries to remove the folder; a removal that fails is logged, naming
  the folder, and the folder stays until a later server start removes it
  (once it is a day unchanged and its server is gone). Until then, what the
  task wrote there stays on disk. A task in a container or a pod keeps the
  image's own home and `/tmp`, new with each one, and gets none of the cache
  paths below (see [Tasks in containers](/operate/self-hosting/task-containers)).
  The model and package caches keep the engine's locations, so a task
  finds the models and wheels earlier launches downloaded: `HF_HOME`,
  `TORCH_HOME`, `NLTK_DATA`, `EASYOCR_MODULE_PATH`, `DOCTR_CACHE_DIR`,
  `UV_CACHE_DIR` and `PIP_CACHE_DIR` pass as you set them, and each one you
  leave unset is set to its tool's default under the engine account's home
  (`~/.cache/huggingface` or `$XDG_CACHE_HOME/huggingface`, `~/.cache/torch`
  or `$XDG_CACHE_HOME/torch`, `~/nltk_data` or, on Windows when that does
  not exist, `%APPDATA%\nltk_data`, which the engine creates, `~/.EasyOCR`,
  `~/.cache/doctr`, `~/.cache/uv` or `$XDG_CACHE_HOME/uv` or
  `%LOCALAPPDATA%\uv\cache` on Windows, `~/.cache/pip` or
  `$XDG_CACHE_HOME/pip` or `~/Library/Caches/pip` on macOS or
  `%LOCALAPPDATA%\pip\Cache` on Windows). A value starting with `~` for
  `HF_HOME`, `TORCH_HOME` or `PIP_CACHE_DIR`, whose tools expand it, is
  expanded against the engine account's home. When you opt `MODULE_PATH`
  (EasyOCR's fallback name) in through `RR_SUBPROCESS_ENV` and leave
  `EASYOCR_MODULE_PATH` unset, `EASYOCR_MODULE_PATH` takes `MODULE_PATH`'s
  value, so EasyOCR uses the folder you chose. These folders hold downloaded
  models and wheels, not credentials; keep no credential in them (a Hugging
  Face token file under `HF_HOME` included). This keeps a task from being
  told where the engine account's home is, but for these caches' paths;
  keeping it from reading that home by its path is the host's file
  permissions' job
- an `RR_SUBPROCESS_ENV` prefix that would have to be narrowed (a bare `*`,
  or a prefix such as `AWS_*`, `A*`, `RR_*`, `HF_*` or `AWS_S3_*` that covers
  or falls inside a variable or family it never passes) is refused: the
  engine does not start, and no task starts, until the entry is replaced by
  the names the tasks need. The error names the entry
- an `RR_SUBPROCESS_ENV` entry naming a vendor tracing or telemetry switch
  (`LANGSMITH_*`, `LANGCHAIN_*`, `OTEL_*`, `MISTRAL_OTLP_*`,
  `MISTRAL_SDK_TELEMETRY`, `ENABLE_GCS_PYTHON_CLIENT_OTEL_TRACES`), or a prefix
  spanning or inside one, refuses server start and every task's start, naming
  the entry. None of these reaches a task by default on any engine; self-hosted
  opt-in is unchanged
- no node uses the engine host's own Google identity (Google Cloud
  Application Default Credentials), on a managed or a self-hosted engine:
  `tool_vertex_search`, `db_firestore` and `tool_gcs` take a Google
  connection whose credential is a service account, with its JSON key, and
  a connection of another kind is refused for them
- a variable that passes only by a prefix does
  not pass when its name looks like a secret: a `_`-separated part of it
  starts or ends with `TOKEN`, `TOKENS`, `AUTHTOKEN`, `APITOKEN`,
  `ACCESSTOKEN`, `SESSIONTOKEN`, `BEARER`, `KEY`, `KEYS`, `APIKEY`,
  `APIKEYS`, `ACCESSKEY`, `SECRETKEY`, `PRIVATEKEY`, `SECRET`, `SECRETS`,
  `CLIENTSECRET`, `PASSWORD`, `PASSWORDS`, `PASSWD`, `PASS`, `PASSPHRASE`,
  `PWD`, `CREDENTIAL`, `CREDENTIALS`, `CREDS` or `AUTH` (so
  `HF_OPENAI_KEY2`, `TORCH_AUTHORIZATION` and
  `NVIDIA_DBPASSWORD` stay behind too). The known settings this would
  catch pass by name: `TOKENIZERS_PARALLELISM`, `TIKTOKEN_CACHE_DIR`,
  `PIP_KEYRING_PROVIDER`, `UV_KEYRING_PROVIDER` and `PYTHON_KEYRING_BACKEND`.
  Any other name you list exactly in `RR_SUBPROCESS_ENV` passes
- a variable the task would get whose value holds a URL with a user name or
  password in it (`scheme://user:password@host`, in any item of a list
  separated by spaces or commas), whatever its name (`PIP_CONSTRAINT`,
  `HF_ENDPOINT`, a variable you opted in), is refused: the engine does not
  start, and no task starts, until it is set without credentials or unset. So
  is a package index, find-links, mirror or proxy variable (`PIP_INDEX_URL`,
  `PIP_EXTRA_INDEX_URL`, `PIP_FIND_LINKS`, `PIP_PROXY`, `UV_INDEX_URL`,
  `UV_EXTRA_INDEX_URL`, `UV_DEFAULT_INDEX`, `UV_INDEX`, `UV_FIND_LINKS`,
  `UV_PYTHON_INSTALL_MIRROR`, `UV_PYPY_INSTALL_MIRROR`, `UV_PUBLISH_URL`,
  `UV_PUBLISH_CHECK_URL`, `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
  `FTP_PROXY`) holding `user:password@host` without a scheme. Leaving it out
  would send package installs to the public index, or out without the proxy.
  The error names the variable, never its value. Any `@` after a URL's scheme
  counts, so write an `@` in a path as `%40`. Only the URL's user name and
  password are looked at: a token in a URL's path or query
  (`https://host/<token>/simple`, `?token=`) is not seen, so give a hosted
  engine an index that needs none
- a pipeline's own arguments carry options only, and of the engine's options
  only `--trace`: any other argument (one not starting with `-`), any other
  option (`--log.file`, `--paths.*` and the like) and the pipeline's own copy
  of an option the engine sets (listed below) refuses the run, naming the
  option, never its value. A `--trace` value that is not the engine's own
  trace level names (such as `debugOut`), separated by commas without spaces,
  refuses the run; the same holds for the `trace` parameter of `POST /task`

On every engine, hosted or self-hosted, `HYDRA_DB_BASE_URL`, `REDUCTO_BASE_URL`,
`TWELVELABS_BASE_URL`, and `LLAMA_CLOUD_BASE_URL` are no longer read by their
nodes; set the address in the node's connection (Custom endpoint or region).
While one is set in the engine's environment (for `HYDRA_DB_BASE_URL`, when it
names an endpoint other than the public API), any pipeline holding its node is
refused before start, even when the variable is not opted in via
`RR_SUBPROCESS_ENV`.

On every engine, hosted or self-hosted, a pipeline may not hold the engine's
`$ENV[...]` macro, which would read the engine's own environment: whatever
the platform left in a task's environment on a hosted engine, the operator's
on a self-hosted one. The check is wider than the engine's own trigger: any
case, with each `%name%` able to stand for any text, anywhere in a key or a
value, at any depth, in the components, their configuration and the
pipeline's own fields (a stored setting's value counts like any other value;
nothing is decrypted first). Validate reports each place, and every start
refuses the run before an engine starts, with:

> `<component>: <field> holds $ENV[...], which the engine would read from its own environment; no engine takes one. Put the value in the node’s settings or its connection.`

It names the component and the field, never the value. A pipeline's own
argument that could spell `$ENV[`, and the `trace` parameter of `POST /task`,
refuse the run in the same way: `The pipeline argument <option> holds $ENV[...],
which the engine would read from its own environment; no engine takes one.
Remove it from the arguments.`

On every engine, hosted or self-hosted, a `${...}` placeholder in a pipeline
is ordinary text, whatever its name (`${ROCKETRIDE_OPENAI_KEY}`, `${HOME}`)
and wherever it sits: in any key or value of the components, their
configuration or the pipeline's own fields, alone or inside a longer string.
Nothing fills it: not the server, not the engine, not a client, and the
server takes no environment from a client to fill it from. Its setting takes it
as it takes any other text (a setting that must be a number refuses it), so the
placeholder reads the same for every caller. A secret belongs in the
node's connection, and any other value is written in the node's setting. No
pipeline reads an organisation's, team's or user's variables.

On every engine, a pipeline's own copy of an option the engine sets on a
task's command line is not passed to the task: `--autoterm`, `--monitor`,
`--data_port`, `--data_host`, `--data_token_sha256`, `--oauth-broker`,
`--media-ffmpeg`, `--media-ffmpeg-timeout` and `--dumps`, written with `=` or
as two arguments, in any case, nor is its own `--modelserver` where the
engine names a model server. A self-hosted engine drops each without a word;
a hosted engine refuses the run, naming the option (its own `--modelserver`
always).

Three server settings reach a task without being in its environment. The
server reads `RR_OAUTH_BROKER_URL` (a self-hosted OAuth broker),
`RR_MEDIA_FFMPEG` (the FFmpeg executable the media nodes run) and
`RR_MEDIA_FFMPEG_TIMEOUT` (the bound on each FFmpeg encode, in seconds) from
its own environment and hands each to every task as a command-line flag; no
task sees them in its environment. An engine whose `RR_OAUTH_BROKER_URL` is
not an `https://` URL with a host, or carries a user name or password,
refuses to start, self-hosted included, and names the setting, never its
value.

An engine started with a retired spelling of one of its own settings refuses
to start and names the replacement (`ROCKETRIDE_MOCK` is now `RR_MOCK`; the
data-core provisioner's `ROCKETRIDE_DB_BROKER_URL` and
`ROCKETRIDE_DB_BROKER_TOKEN` are now `RR_DB_BROKER_URL` and
`RR_DB_BROKER_TOKEN`; the media toolkit's `MEDIA_TOOLKIT_FFMPEG` and
`ROCKETRIDE_MEDIA_FFMPEG_TIMEOUT` are now `RR_MEDIA_FFMPEG` and
`RR_MEDIA_FFMPEG_TIMEOUT`; the engine's crash-reporting overrides
`ROCKETRIDE_CRASHPAD_HANDLER` and `ROCKETRIDE_CRASHDB_DIR` are now
`RR_CRASHPAD_HANDLER` and `RR_CRASHDB_DIR`). A standalone engine's API key is `RR_APIKEY`; `ROCKETRIDE_APIKEY`
is what a client sends, and an engine that has it but not `RR_APIKEY` refuses
to start.

| Variable            | Effect                                                                                                                                                                                                                                                                                           |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `RR_SUBPROCESS_ENV` | Extra variables to pass to tasks: names separated by commas or spaces, a trailing `*` for a prefix (`SLACK_BOT_TOKEN,GH_*`). A bare `*` passes the whole environment except the `ROCKETRIDE_` variables (above) and the names below; use a bare `*` only on a single-user install. No entry passes a `ROCKETRIDE_` variable. A hosted engine refuses to start, and refuses every task, under a bare `*`, or under a prefix that covers a variable it never passes (such as `AWS_*`, `RR_*` or `HF_*`), and names the entry. |
| `RR_PROC_PRIVATE`   | `1` makes the engine and each task restrict their sensitive `/proc/<pid>` entries (environment, memory, open files) to root. Linux only. Hosted engines turn this on automatically.                                                                                                              |
| `RR_DUMPABLE`       | Linux only. The engine and each task clear their dumpable flag as they start, so the kernel writes no core dump of their memory (also through a piped `core_pattern`), their sensitive `/proc/<pid>` entries are root-only, and a same-user debugger cannot attach. `1` keeps the flag, for development; hosted engines ignore it, and `RR_PROC_PRIVATE=1` overrides it. |

The engine's own secrets never reach a task, whatever `RR_SUBPROCESS_ENV`
names, a prefix such as `RR_*` and a bare `*` included: `RR_APIKEY`,
`RR_MCP_ENGINE_AUTH`, `RR_DATACORE_GRANT_KEY`, `RR_DB_BROKER_TOKEN`,
`RR_DB_BROKER_URL`, `RR_STORE_URL` and `RR_DB_URL` (a URL may carry
credentials), `RR_STORE_SECRET_KEY`, `RR_SIGNING_KEY`,
and the hosted server's `RR_ENCRYPTION_KEY`,
`RR_REDIS_URL`, `RR_STRIPE_SECRET_KEY`, `RR_STRIPE_WEBHOOK_SECRET`,
`RR_STRIPE_CONNECT_WEBHOOK_SECRET`, `RR_MCP_PROXY_CLIENT_SECRET`,
`RR_ZITADEL_SERVICE_TOKEN`, `RR_LAMBDA_SERVICE_TOKEN` and
`RR_MODEL_SERVER_AUTH_TOKEN`. The broker's retired
`ROCKETRIDE_DB_BROKER_URL` and `ROCKETRIDE_DB_BROKER_TOKEN` spellings never
reach a task either, nor does `RR_PARAM_TOKEN_SECRET`: the engine no longer
seals a pipeline's parameters, so nothing reads it, but a deployment that
still sets it keeps the same guarantee. On a hosted engine, the same holds for
the cloud identity and Hugging Face variables listed above.

Set them in the engine's own environment or its `.env` file. Pipelines cannot
change `RR_` variables.

Limits of `RR_PROC_PRIVATE`:

- Entries such as `cmdline` and `status` stay readable to everyone.
- A process is covered only after its startup code has run, and only that
  process: other programs the engine or a task starts are not covered.
- While a crash dump is being written, the crashing process is readable again.
- Same-user debuggers (`gdb`, `py-spy`) can no longer attach, and the kernel
  writes no core dumps for these processes.
- A task that cannot make itself private exits without running pipeline code.
  If the engine itself cannot, it logs a warning and keeps serving.

For strict separation between pipelines, run them under different OS users or
in separate containers: `--runtime=docker` starts every task in a container of
its own (see [Tasks in containers](/operate/self-hosting/task-containers)).

### A model's own repository code

The embedding (sentence-transformers) and named-entity (transformers) nodes
load Hugging Face models without running any code from the model's own
repository: `trust_remote_code` is off. None of their shipped models needs
it. A model that does (its `config.json` names classes of its own in
`auto_map`), chosen in a node's custom Model setting, is refused when it
loads, naming the model and the setting. On a self-hosted engine you can
allow such a model by naming its exact id in `RR_TRUSTED_MODEL_CODE`, a
comma-separated list (no wildcard, no prefix): the task's loaders and the
model server read it from their own environment. A hosted engine refuses to
start with `RR_TRUSTED_MODEL_CODE` set, and so does each task: there, the
embedding and named-entity nodes run no model's repository code.

Not covered yet: the background removal (`background_removal`) and image
caption (`caption`) nodes load the model their profile names (BiRefNet,
Florence-2) with `trust_remote_code` on, at the revision the profile pins.
They run that model's
repository code on every engine, a hosted one included, and
`RR_TRUSTED_MODEL_CODE` does not change it.

The default is in the task's own code (its model loaders), not in the
server. A task the server starts as a process runs the server's own code, so
it has the default at once. A task in a container or a pod runs the code of
its image: it has the default only when the image was built from a release
that has it, and an image built before that still runs every model's
repository code. Rebuild the task image when you upgrade.

## Network exposure

The engine binds to `localhost` by default:

- **Port 5565** — WebSocket API (SDK / CLI connections).
- **Source-node HTTP endpoints** (Webhook, Chat, Dropper) — the port is set
  per node in the pipeline config; 5567 is the conventional choice used in
  examples and integrations, not a fixed engine bind.
- **Task data ports** — under `--runtime=spawn` each running pipeline
  listens on `localhost`, on a port from a pool that starts at
  `--base_port` (20000 by default), for the engine
  only. It accepts a connection only with that pipeline run's own token, which
  the engine keeps and replaces on every start; the pipeline's process is given
  only a hash of it. The engine connects as soon as the process reports its
  listener, and over that connection the process may ask the engine only for
  the commands the engine registered for it — today one, `spend.check`, which
  asks whether the run's own organization may open a pipe. Its `/status`
  endpoint accepts only that token. Under `--runtime=docker` a task listens on
  port 5570 inside its own container (see
  [Tasks in containers](/operate/self-hosting/task-containers)); where the
  engine cannot dial the container's own address, that port is also published
  on a pool port of the host's `127.0.0.1`. Other containers on the same Docker
  network can reach port 5570 too, so there the per-run token is what keeps
  them out. Under `--runtime=k8s` it listens on port 5570 of its own pod, which
  the engine dials at the pod's address or through a forwarded pool port of its
  own `127.0.0.1`; any pod the cluster's network lets through can reach that
  port, and the token keeps those out as well.

Only the source-node HTTP port needs to be accessible to external callers when
you're using a webhook-based source. Port 5565 is a management interface;
expose it only to trusted clients on a private network or behind a VPN.

For production deployments, put the engine behind a reverse proxy (nginx,
Caddy, AWS ALB) that terminates TLS and enforces rate limiting before traffic
reaches the engine.

## Endpoint authentication

A Webhook, Chat, or Dropper source node generates no credential of its own.
When the pipeline starts, the node's Endpoint Info shows its address,
`developerId.pipelineId.source`, and its URL, `<server>/webhook/<address>`. The
server's HTTP data doors are `<server>/webhook/<address>` and
`<server>/task/data/<address>`. A key scoped to one exact endpoint (not a `.*`
pattern) may also post to the bare `/webhook`. The 3.x paths
`/webhook/{project_id}/{source}` and `/task/data/{project_id}/{source}` are
gone. Every request carries an account API key (`rr_...`) in the
`Authorization: Bearer <key>` header, and the server checks on every call that
the key's account may send to that address. Whose key is on the request is who
pays. A URL never carries a credential: `?auth=` is not accepted. The URL may
root the address at one rung (`<server>/webhook/=team/<tid>/<address>`); the
root is a selector, never a way out of a key's scope, and an endpoint-scoped
key's frozen team refuses every other team root.

- **Endpoint-scoped key** - minted from the Endpoint Info panel: permission
  `task.data` on that one address, frozen to your home team. Hand this one to
  external systems that can set a request header (n8n, scripts, partners); it
  reaches nothing else. An `endpoints`-scoped key never resolves `@spec` — its
  name calls start at `@me`, so use a full account key or the IDE to test
  against a Play'd run. A native provider webhook that cannot add a header,
  such as GitHub's or Stripe's (they sign the request with their own secret),
  needs an HTTPS relay that verifies the provider's signature, then adds the
  key and forwards the request: the server does not check provider signatures.
- **Account key** - your whole account, for first-party callers and your own
  automation. Do not share it.

Keys persist until they expire or you revoke them in your API keys, so revoke
an endpoint key when the system holding it no longer needs it. Stopping or
restarting a pipeline does not change its address or its keys.

## MCP authentication

The engine's built-in [MCP server](/connect/mcp/http) (`/mcp`) accepts two
credentials and rejects everything else:

- **OAuth access token**, for Claude, ChatGPT, Cursor, VS Code and other OAuth
  clients. The client discovers the sign-in flow from the endpoint itself.
- **RocketRide API key** (`rr_...`), sent as `Authorization: Bearer rr_...`, for
  scripts, CI jobs and any client that cannot open a browser.

No other credential is accepted on this endpoint: a PKCE exchange code (`cd_`)
never grants access to `/mcp`. The only exception is the `MCP_DEV_NO_AUTH=1` development
bypass, which the engine honors only on a loopback address. A self-hosted engine on a non-loopback address refuses OAuth
tokens until `MCP_EXPECTED_AUDIENCE` is set; see
[Self-hosting the MCP server](/connect/mcp/http/self-hosting).

## Pipeline file security

A `.pipe` file is plain JSON, and what a node's setting holds is stored in it
in plain text. It holds no key: a node names its connection
(`"connection": "<name>"`), and the key stays in the keyring. Nothing in a
pipeline is filled in from an environment at run time: a `${...}` placeholder
stays as written.

A key someone typed into a node's setting by hand is still in the file: the
server refuses such a pipeline at validate and start, but the file already holds
the key. Check a pipeline file for keys before you commit or share it.

In CI/CD, keep keys in connections on the server the pipeline runs on; the
pipeline file names the connection and holds no key.

## Dependency scanning

The RocketRide codebase runs automated dependency scanning: CodeQL via
GitHub's default setup, plus Trivy and OpenSSF Scorecard on pushes to
`develop`/`main` and on scheduled runs. See [Security](/support/security-policy) for the
vulnerability reporting process and SLA.

## Related

- [Best Practices](/guides/best-practices): credential management patterns.
- [Self-hosting](/operate/self-hosting): network configuration.
- [MCP Server](/connect/mcp/http/connect#authentication): MCP-specific authentication.
- [Security policy](/support/security-policy): vulnerability reporting.
