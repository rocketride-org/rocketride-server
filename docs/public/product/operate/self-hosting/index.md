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

   This downloads the engine archive only. It does not download the nodes zip
   described below; download that separately from the same release.

   ```bash
   PLATFORM=linux-x64
   TAG=$(curl -fsSL "https://api.github.com/repos/rocketride-org/rocketride-server/releases?per_page=100" \
     | grep -oE '"tag_name": *"server-v[0-9]+\.[0-9]+\.[0-9]+"' | grep -oE 'server-v[0-9.]+' | sort -V | tail -n1)
   ARCHIVE="rocketride-server-${TAG#server-}-$PLATFORM.tar.gz"
   curl -fLO "https://github.com/rocketride-org/rocketride-server/releases/download/$TAG/$ARCHIVE"
   ```

3. Extract it. The folder is your **runtime directory**: it contains the `engine`
   binary and its `ai/` runtime.

The archive carries the engine and the nodes it needs itself. The other nodes
are in `rocketride-nodes-<version>.zip` on the same release. Download it too and
put it in a `nodes/` folder beside the runtime directory
(`rocketride-engine/../nodes/`): a run gets the nodes its pipeline names from
there, so no node code is downloaded at run time. A node's Python packages and
models still install on first use; provision them in advance for an offline host.
Only 4.0 and later releases publish this zip. A release before 4.0, such as
`server-v3.6.0`, has no `rocketride-nodes-<version>.zip` (its URL returns 404)
and needs no `nodes/` folder: skip this step, because its archive carries the
nodes itself.
To upgrade, extract the new release into a new, empty runtime directory, and put
its node archive in the `nodes/` folder beside it. Do not copy the old runtime
directory's `nodes/`: a `nodes/<name>/` folder an older release left there is
loaded instead of the node in the archive, and nothing replaces it. Copy only the
nodes you wrote yourself into the new runtime directory's `nodes/`, from the old
runtime directory's `nodes/` and from the `local_nodes/` folder inside the folder
you passed with `--node_path`, which the engine no longer reads. A node from
`local_nodes/` was imported as `local_nodes.<name>`: set the `path` in its `services.json` to
`nodes.<name>`, change its absolute `local_nodes.` imports to `nodes.`, and change
`from local_nodes import <x>` to `from nodes import <x>`.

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
A key is the node's connection, chosen in Settings > Agent Connections; the
pipeline never holds it. A node with no connection takes its key in its own
setting. No pipeline takes a `${...}` placeholder: validate and every start
refuse one, and the engine fills nothing from its environment. See
[Nodes](/nodes) for each provider's required keys.

## Related

- [Cloud](/operate/cloud): the managed alternative.
- [Tasks in containers](/operate/self-hosting/task-containers): run each
  pipeline in a container of its own (`--runtime=docker`).
- [WebSocket protocol](/connect/websocket): what clients speak to the engine.
- [Runtime & engine](/concepts/runtime-engine): what the engine does with a
  pipeline.
