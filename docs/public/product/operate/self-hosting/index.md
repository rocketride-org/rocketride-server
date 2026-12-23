---
title: Self-hosting
description: Run the RocketRide engine on your own machine when you want full control over where data and model calls go. It is the same engine that powers Cloud.
---

# Self-hosting

Run the RocketRide [engine](/concepts/runtime-engine) on your own machine when you
want full control over where data and model calls go. It is the same engine that
powers [Cloud](/operate/cloud); only the operator changes.

> **Fastest path:** the [VS Code extension](/clients/vscode) manages a
> local runtime for you while you build, with no manual setup. Use the steps below
> when you want to run the engine as a standalone service. Setting it up from a
> coding agent? The [coding-agents start page](/quickstart/coding-agents) has the
> copy-paste Docker commands to run the engine, check it and connect over MCP.

## Get the engine

Download a release build, no build toolchain required.

1. Open the
   [releases page](https://github.com/rocketride-org/rocketride-server/releases)
   and choose the latest **RocketRide Server** release (tags look like
   `server-vX.Y.Z`; ignore the client and extension releases and the
   prereleases).
2. Download the archive for your platform. `<version>` is the tag without
   `server-`, so it keeps the leading `v` (tag `server-vX.Y.Z`, archive
   `rocketride-server-vX.Y.Z-linux-x64.tar.gz`):

   | Platform              | Asset                                          |
   | --------------------- | ---------------------------------------------- |
   | Linux (x64)           | `rocketride-server-<version>-linux-x64.tar.gz` |
   | macOS (Apple Silicon) | `rocketride-server-<version>-darwin-arm64.tar.gz` |
   | Windows (x64)         | `rocketride-server-<version>-win64.zip`        |

   On Linux or macOS, this finds the latest server release and downloads the
   right archive for you (set `PLATFORM` to `darwin-arm64` on a Mac):

   ```bash
   PLATFORM=linux-x64
   TAG=$(curl -fsSL "https://api.github.com/repos/rocketride-org/rocketride-server/releases?per_page=100" \
     | grep -oE '"tag_name": *"server-v[0-9]+\.[0-9]+\.[0-9]+"' | grep -oE 'server-v[0-9.]+' | sort -V | tail -n1)
   ARCHIVE="rocketride-server-${TAG#server-}-$PLATFORM.tar.gz"
   curl -fLO "https://github.com/rocketride-org/rocketride-server/releases/download/$TAG/$ARCHIVE"
   ```

3. Extract it. The folder is your **runtime directory**: it contains the `engine`
   binary and its `ai/` runtime.

The archive is the whole install: it carries the engine and every node. The
server publishes its nodes when it starts, and a run gets the nodes its pipeline
names from the server, so no node code is downloaded from the internet at run
time. A node's Python packages and models still install on first use; provision
them in advance for an offline host.
Upgrading from 3.6? The pipelines you saved there need rewriting before 4.0
runs them: see [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6).
To upgrade, extract the new release into a new, empty runtime directory, and
carry over the state the old one holds: see [Upgrade](#upgrade). Do not
copy the old runtime directory's `nodes/`: a `nodes/<name>/` folder an older
release left there is loaded instead of this release's node, and nothing
replaces it. The nodes you wrote yourself do not go there either: move them to a
folder of their own and name it when you start the engine, see
[Add your own nodes](#add-your-own-nodes).

```bash
# $ARCHIVE comes from the download command above; if you downloaded by hand, use that file name
mkdir rocketride-engine && tar -xzf "$ARCHIVE" -C rocketride-engine
cd rocketride-engine
```

> **Building from source instead?** That path is for contributors and is documented
> in the repository's development guide
> ([`docs/development/index.md`](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/index.md)),
> which also covers the Docker Compose stack that bundles the engine with its data
> stores. The steps below apply to the runtime directory either way.

## Set up and start listening

The extracted archive is your runtime directory.

On Linux, install the runtime dependency `libgomp1` before starting. You do not
need libc++: the engine ships its own in `./lib`.

```bash
# Debian / Ubuntu
sudo apt-get update && sudo apt-get install -y libgomp1
# Fedora / RHEL
sudo dnf install -y libgomp
# Alpine
sudo apk add libgomp
```

The OCR nodes also load the OpenCV system libraries. If you use them, install
these as well (the engine container image adds the same set):

```bash
# Debian / Ubuntu
sudo apt-get install -y libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 libxcb1
```

From inside the runtime directory, start the engine. This binds to `127.0.0.1`
(localhost only) by default:

```bash
# Linux / macOS
./engine ./ai/eaas.py --host=127.0.0.1

# Windows
engine.exe ./ai/eaas.py --host=127.0.0.1
```

The engine now listens for the [WebSocket protocol](/connect/websocket) on port
**5565**. Only pass `--host=0.0.0.0` (all interfaces) once the engine sits behind
TLS and authentication — see [Connect a client](#connect-a-client) below.

To keep the engine running after the terminal closes, start it with `nohup` and
send its output to a log file:

```bash
nohup ./engine ./ai/eaas.py --host=127.0.0.1 > engine.log 2>&1 &
```

On a server, run it as a systemd service instead. This unit file is a minimal
example (`/etc/systemd/system/rocketride.service`). Replace `/opt/rocketride-engine`
with your runtime directory and `rocketride` with the user that owns it:

```ini
[Unit]
Description=RocketRide engine
After=network.target

[Service]
User=rocketride
WorkingDirectory=/opt/rocketride-engine
ExecStart=/opt/rocketride-engine/engine ./ai/eaas.py --host=127.0.0.1
EnvironmentFile=/etc/rocketride/engine.env
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

A service does not inherit variables exported in your shell. Put the engine's
settings, such as `RR_APIKEY=<key>` and any provider keys, one `NAME=value` per
line in the file named by `EnvironmentFile`, and keep it private:
`sudo install -d /etc/rocketride && sudo install -m 600 -o root -g root /dev/null /etc/rocketride/engine.env`
creates it, then edit it as root (systemd reads it as root, so the service user
needs no access).

The engine also needs a writable data directory beside the runtime directory
(`/opt/data` for `/opt/rocketride-engine`) and exits at startup if it cannot
write there. Owning the runtime directory does not cover it, so create it:
`sudo install -d -o rocketride -g rocketride /opt/data`.

Then run `sudo systemctl daemon-reload && sudo systemctl enable --now rocketride`.

## Where the engine keeps its state

The engine keeps what it must not lose in four places. Back up all four, and
keep them across an upgrade:

| What               | Where                                                                                                              | Notes                                                                                                                                                                                                                                                                                                                     |
| ------------------ | ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Saved connections  | `~/.rocketlib/credentials.json` and `credentials.key` beside it, in the home folder of the user the engine runs as | The connections added in Settings > Agent Connections, encrypted with the key in `credentials.key`. Keep the two files together: one is unreadable without the other. `credentials.key` is a secret: store the backup as you store passwords. The engine writes the two files readable by its user alone. |
| Server variables   | `.env` in the runtime directory                                                                                    | Present once a client has saved a server variable; the engine reads it at start.                                                                                                                                                                                                                                          |
| Account file store | `~/.rocketlib/store` in the home folder of the user the engine runs as                                             | What users and apps save on this server: their files, saved pipelines, published apps and run logs. `RR_STORE_URL` moves it (to another folder, or to S3 or Azure Blob); then back up that store instead.                                                                                                                 |
| Task data          | `data/` beside the runtime directory (`/opt/data` for `/opt/rocketride-engine`)                                    | Every task's working folder.                                                                                                                                                                                                                                                                                              |

The engine checks the account file store before it serves: it writes one
small test file (`.store-probe-<random>`) under the store's prefix or folder,
reads it back and deletes it, and refuses to start, naming the step that
failed, when it cannot. For an S3 or Azure Blob store this means:

- The store's identity needs write and delete permission under the
  configured prefix, not only read.
- On a versioned S3 bucket, each start leaves one delete-marked version of
  the test object behind. A lifecycle rule that expires noncurrent versions
  removes them.
- A bucket or container under a policy that refuses deletes (S3 Object Lock,
  an Azure immutability policy or legal hold) fails the delete, so the
  engine refuses to start on it.

The rest of the home folder holds caches (Python packages, downloaded models)
that the engine fills again when they are missing.

The home folder is the one of the user the engine runs as, so the saved
connections are at:

| Install                                        | Saved connections                                                                                                                                                              |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Runtime directory started from a shell         | `~/.rocketlib/` of that user (`%USERPROFILE%\.rocketlib\` on Windows)                                                                                                          |
| Runtime directory under the systemd unit above | `.rocketlib/` in the home folder of the unit's `User=` (`rocketride`)                                                                                                          |
| VS Code extension, local engine                | your own `~/.rocketlib/` (`%USERPROFILE%\.rocketlib\` on Windows)                                                                                                              |
| VS Code extension, service mode                | the service's account: `C:\Windows\System32\config\systemprofile\.rocketlib\` (Windows, LocalSystem), `/var/root/.rocketlib/` (macOS, root), `/root/.rocketlib/` (Linux, root) |
| Docker image                                   | `/home/rocketride/.rocketlib/` (`HOME` is `/home/rocketride`): see [Docker](/operate/self-hosting/docker#persistence)                                                          |
| Kubernetes chart                               | `/home/rocketride/.rocketlib/`, on the pod's home volume: see [Kubernetes](/operate/self-hosting/kubernetes#what-survives-an-upgrade)                                          |

They stay where they are across an engine upgrade wherever the home folder
does: a container must keep its home folder on a volume.

Every engine one user runs reads the same two files, so two engines of one
user (a development server and the VS Code extension's local engine, for
example) share their saved connections: a connection saved in one is listed
in the other.

An engine keeps no saved connections, and logs one warning at start saying
why, when it has no home folder (`HOME` is not set, `USERPROFILE` on
Windows, and none is known for its user), or, on Linux and macOS, when its
`.rocketlib` folder is a symbolic link, is owned by another user, or can be
written by other users. Every node that needs a connection then fails until
that is fixed.

## Add your own nodes

The runtime directory's own `nodes/` is not the place for a node you wrote: the
engine does not look for new nodes there, and refuses a pipeline that names one.
There are two ways to add a node.

**Start the engine with `--nodes`.** Keep your nodes in a folder that is itself
named `nodes`, outside the runtime directory so that an upgrade leaves it alone.
It holds one folder per node, such as `/opt/my-nodes/nodes/my_node/` with the
node's `services.json` in it. Name the `nodes` folder in the start command, or
in the `ExecStart` line of the systemd unit:

```bash
./engine ./ai/eaas.py --host=127.0.0.1 --nodes=/opt/my-nodes/nodes
```

The nodes that ship with RocketRide stay available beside yours. The engine
reads the folder when it starts: restart it after you add a node or change its
`services.json`. If the folder does not exist, the engine still starts and says
so in its log only, but it then refuses every pipeline with `No such file or
directory`. Tasks that run in containers or pods (`--runtime=docker` or
`--runtime=k8s`) cannot use these nodes: publish them instead.

**Publish the node to the engine.** This works for a Python node, with any
runtime:

```bash
rocketride deploy add my_node.rrnode --kind node --deploy-to @me
```

The command talks to the engine named by `ROCKETRIDE_DEPLOY_URI` and
`ROCKETRIDE_DEPLOY_APIKEY` (see [CLI](/connect/cli)). `@me` makes the node
available to your own runs; name a team instead to make it available to the
team's runs.
[Publishing a node](https://github.com/rocketride-org/rocketride-server/tree/develop/docs/development/nodes#publishing-a-node)
says what the `.rrnode` file holds and how the node must be named in it.

**Moving nodes from an earlier release.** The nodes you wrote are in the old
runtime directory's `nodes/`, or in the `local_nodes/` folder inside the folder
you passed with `--node_path`, which the engine no longer reads. Copy each one
into your own `nodes` folder, then change it:

- In its `services.json`, put a namespace before the name in `protocol`:
  `my_node://` becomes `rocketride.my_node://`. Pipelines then name the node
  `rocketride.my_node`.
- A node from `local_nodes/` was imported as `local_nodes.<name>`: set the
  `path` in its `services.json` to `nodes.<name>`, change its absolute
  `local_nodes.` imports to `nodes.`, and change `from local_nodes import <x>`
  to `from nodes import <x>`.

A node can need more changes than these:
[Converting a Custom Node from 1.x](https://github.com/rocketride-org/rocketride-server/tree/develop/docs/development/nodes#converting-a-custom-node-from-1x)
lists them.

## Upgrade

The server variables are inside the runtime directory, so a new runtime
directory starts without them. Copy them over before you start the new
release:

```bash
# Stop the engine (systemd: sudo systemctl stop rocketride)

# Extract the new release beside the old one, so both see the same data/ folder
mkdir rocketride-engine-new && tar -xzf "$ARCHIVE" -C rocketride-engine-new

# Carry over the server variables (.env may not exist)
cp -p rocketride-engine/.env rocketride-engine-new/ 2>/dev/null || true

# Only when RR_STORE_URL names a folder INSIDE the runtime directory (see below):
# carry that folder over too, at the same path
# cp -a rocketride-engine/<store folder> rocketride-engine-new/<store folder>

# Swap the folders, then start the engine again
mv rocketride-engine rocketride-engine-old && mv rocketride-engine-new rocketride-engine
```

The saved connections (`~/.rocketlib/credentials.json` and `credentials.key`),
the account file store at its default place (`~/.rocketlib/store`) and the
task data folder are outside the runtime directory and stay where they are.

A store you placed yourself is where `RR_STORE_URL` says. When that is a
folder inside the runtime directory (a `filesystem://` URL under
`rocketride-engine/`, or a relative path, which is read against the folder
the engine starts in), the swap above leaves it behind in the old folder:
copy it into the new one at the same path before the swap, as the commented
line shows, or move it outside the runtime directory and point
`RR_STORE_URL` at its new place. Either way, check after the start that your
pipelines, apps and files are listed before you remove anything.

Remove `rocketride-engine-old` once the new release runs, your connections
are listed in Settings > Agent Connections, and a store that lived inside it
has been checked in its new place.

**Upgrading from an engine that kept the saved connections in the runtime
directory.** An older engine kept `credentials.json` and `credentials.key` in
its runtime directory. This engine reads them only from `~/.rocketlib/` and
does not move them: move them once, by hand, as the user the engine runs as,
before you remove the old runtime directory, and before you save any new
connection. Until you do, Settings > Agent Connections lists none. An engine
that finds the two files beside itself and neither in `~/.rocketlib/` logs a
warning at start naming both places; once a new connection is saved,
`~/.rocketlib/` holds the two files and the warning stops. Moving the old
files after that replaces the new file and its key, and the connections
saved since are lost.

```bash
# As the engine's user; on Windows, move them into %USERPROFILE%\.rocketlib\ instead
mkdir -p ~/.rocketlib && chmod 700 ~/.rocketlib
mv rocketride-engine-old/credentials.json rocketride-engine-old/credentials.key ~/.rocketlib/
```

The [VS Code extension](/clients/vscode)'s local engine is a runtime directory
too (`engine/` under `%LOCALAPPDATA%\RocketRide` on Windows,
`~/Library/Application Support/RocketRide` on macOS, `~/.config/RocketRide` on
Linux; for the service mode, under `C:\ProgramData\RocketRide`,
`/Library/RocketRide` or `/opt/rocketride`), and installing a new engine
version replaces that folder whole. The saved connections are not in it, so an
update keeps them. An `engine/` folder an older engine ran from may still hold
`credentials.json` and `credentials.key`: the update deletes them with the
folder, so move them into the `.rocketlib` folder of the table above once,
with the engine stopped, before you update.

## Verify it is running

The engine serves a public version endpoint on port 5565:

```bash
curl http://localhost:5565/version
```

## Connect a client

Point any [SDK](/clients/typescript) or the [CLI](/connect/cli) at the engine. The
client must send a key. Use the key the engine was started with. An engine started
without `RR_APIKEY` accepts any non-empty value, and only starts that way when
it listens on `127.0.0.1` or `localhost`; on any other address it refuses to start
until the key is set:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

These two are the client's. If you later start the engine from the same shell
it inherits `ROCKETRIDE_APIKEY`, and an engine that has it without its own
`RR_APIKEY` refuses to start. Give the engine the same key
(`export RR_APIKEY=rr_local`), or start it from a shell that does not have the
client's variable.

```typescript
import { RocketRideClient } from 'rocketride';

const client = new RocketRideClient({ uri: 'ws://localhost:5565', auth: 'rr_local' });
await client.connect();
```

Expose the engine beyond localhost and you should put it behind TLS and
authentication: set `RR_APIKEY` in the engine's environment, and clients send
that key as `ROCKETRIDE_APIKEY`. An engine that has `ROCKETRIDE_APIKEY` but not
`RR_APIKEY` refuses to start, so a key meant for it is never silently ignored.
For a clustered deployment, see the Helm chart under `deploy/helm/rocketride/`.

## Provider credentials

Pipelines that call external models or stores need those providers' API keys.
A key is a field of a connection, added in Settings > Agent Connections and
kept in the server's keyring; the pipeline never holds it. A node names its
connection in its config (`"connection": "OpenAI"`), and a run looks the name up
as the runner's own connection, else their home team's, else the workspace's.
Nothing fills a `${...}` placeholder in a pipeline: the server and the engine
fill nothing from an environment. See [Nodes](/nodes) for each provider's
connection fields, and [Agent Connections](/concepts/how-agents-run#agent-connections).

## Related

- [Cloud](/operate/cloud): the managed alternative.
- [Tasks in containers](/operate/self-hosting/task-containers): run each
  pipeline in a container of its own (`--runtime=docker`).
- [WebSocket protocol](/connect/websocket): what clients speak to the engine.
- [Runtime & engine](/concepts/runtime-engine): what the engine does with a
  pipeline.
