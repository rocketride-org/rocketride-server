---
title: Run the Engine in Docker
sidebar_label: Docker
description: The RocketRide engine ships as a published container image, the same one the VS Code extension Docker mode pulls. Run it with Docker in one command.
---

# Run the Engine in Docker

The engine ships as a published container image, the same one the
[VS Code extension's Docker mode](/clients/vscode) pulls. Run it with `docker run`; the quickstart below has the one command.

RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, for companies and pro-builders building durable AI at production scale.

The image name:

```text
ghcr.io/rocketride-org/rocketride-engine
```

> **Setting up from a coding agent?** The
> [coding-agents start page](/quickstart/coding-agents) has a ready-to-run
> `docker run` command plus the health check, the client key and the MCP
> connection, in one place.

## Quickstart

```bash
docker run -d -i --name rocketride-engine --platform linux/amd64 \
  -p 127.0.0.1:5565:5565 \
  -v rocketride-data:/opt/data \
  -v rocketride-home:/home/rocketride \
  --restart unless-stopped \
  --stop-timeout 30 \
  -e RR_APIKEY=rr_local \
  ghcr.io/rocketride-org/rocketride-engine:latest
```

The two volumes keep the task data, the account file store and the saved
connections when the container is replaced (see [Persistence](#persistence)).
`--stop-timeout 30` gives a stopping engine time to end its calls and store the
run logs; Docker's default is 10 seconds.

This command serves the CLI, the SDK and the built-in MCP server (see
[MCP on this engine](#mcp-on-this-engine)). It carries `--platform linux/amd64`,
which Apple Silicon needs and Intel and AMD machines ignore (see
[The image](#the-image)).

Point any client at it and go. The client sends the key the engine was started
with. The engine in the image listens on every interface inside the container, so
it refuses to start without `RR_APIKEY`; pick your own value instead of
`rr_local` if anything but this machine can reach the port:

```bash
export ROCKETRIDE_URI=ws://localhost:5565
export ROCKETRIDE_APIKEY=rr_local
```

The `127.0.0.1:` prefix keeps the engine reachable only from the machine
itself. Widen it only behind TLS and with a strong key (see
[Security](/operate/security)).

## The image

- **Tags:** each release publishes its version tag plus `latest`; prerelease
  builds carry a `-prerelease` suffix. Pin a version tag in production.
- **Platform:** `linux/amd64` only. On Apple Silicon add
  `--platform linux/amd64` (Docker runs it under emulation — fine for
  development; the VS Code extension does the same).
- **Carries every node** in `/opt/rocketride/seed`: the server publishes them at
  start, and a run downloads the ones its pipeline names from the server, so runs
  get their nodes without internet access.
- **Runs as non-root** (user `rocketride`, uid 1000), listens on **5565**, and starts
  the engine bound to all container interfaces — the port mapping above is
  what controls actual exposure.
- **Signed:** images are cosign-signed from CI. Verify keyless:

  ```bash
  cosign verify \
    --certificate-identity-regexp 'https://github.com/rocketride-org/rocketride-server/' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    ghcr.io/rocketride-org/rocketride-engine:latest
  ```

## Configuration

The engine reads configuration from its environment — pass variables with
`-e`/`--env-file`:

- **Provider credentials** for your pipelines (OpenAI, Anthropic, database
  DSNs, …) do not go here: a node's key is a field of the connection it names,
  and nothing fills a `${...}` placeholder in a pipeline — see
  [Self-hosting](/operate/self-hosting#provider-credentials).
- **MCP OAuth settings** if AI assistants will connect to `/mcp` on this
  engine: `MCP_EXPECTED_AUDIENCE` and friends — see
  [MCP self-hosting](/connect/mcp/http/self-hosting).
- **`RR_SWITCH_INTERVAL_MS`** (default `1`, from `0.5` to `5`): how long the
  server's Python interpreter aims to let one thread run before another may
  take over. It is a target, not a limit: a long-running call into compiled
  code can hold the interpreter longer, so other requests can still wait. The
  shorter value reduces how much one pipeline's heavy work slows everyone
  else's requests, at a little switching overhead; `5` is Python's own
  default. Any other value stops the engine at start, naming the range.

## MCP on this engine

The image binds all container interfaces, so the engine treats itself as a
public bind. For the built-in MCP server at `http://localhost:5565/mcp` to work,
the container needs a key that starts with `rr_`. The engine reads its own key
from `RR_APIKEY`, and the [quickstart](#quickstart) command already sets one.

MCP clients then send `Authorization: Bearer rr_local`. The key must start with
`rr_`. The CLI and SDK must send the same key; they read it from
`ROCKETRIDE_APIKEY`. On the container the name is `RR_APIKEY`: an engine that
has `ROCKETRIDE_APIKEY` but not `RR_APIKEY` refuses to start.

When neither `RR_MCP_ENGINE_URI` nor `MCP_RESOURCE_IDENTIFIER` is set, the
engine runs MCP tool calls against itself (`ws://127.0.0.1:<port>`). Engine image
3.6.0 and earlier read `ROCKETRIDE_APIKEY` and `ROCKETRIDE_URI` instead, and
without `ROCKETRIDE_URI=ws://127.0.0.1:5565` they connect tool calls to RocketRide
Cloud, where they fail with `Invalid or revoked API key`. See
[MCP self-hosting](/connect/mcp/http/self-hosting).

## Persistence

The engine keeps its state in four places in the container. A container that
is removed (`docker rm`, an upgrade, `docker compose down`) takes with it
whatever is not on a volume:

| What                                                                                                           | Path in the container                                                                            | Kept by                                                                                                                           |
| -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| Task data, every task's working folder                                                                         | `/opt/data`                                                                                      | the `rocketride-data` volume (`/opt/data` is declared a volume in the image)                                                      |
| Account file store: what users and apps save on this server (files, saved pipelines, published apps, run logs) | `/home/rocketride/.rocketlib/store`, unless `RR_STORE_URL` names another store                   | the `rocketride-home` volume on `/home/rocketride` (it also keeps the package and model caches, so they are not downloaded again) |
| Saved connections (Settings > Agent Connections)                                                               | `/home/rocketride/.rocketlib/credentials.json` and `/home/rocketride/.rocketlib/credentials.key` | the `rocketride-home` volume on `/home/rocketride`. Without it they are lost with the container                                   |
| Server variables a client saved                                                                                | `/opt/rocketride/.env`, when present                                                             | no volume: it is in the engine's own folder, which is the image. Copy it out and back in on every upgrade (below)                 |

Back up both volumes. `credentials.key` is the key that `credentials.json` is
encrypted with: keep the two together, and store the backup as you store
passwords. With `RR_STORE_URL` set to an S3 or Azure Blob store, the store
lives there, and that is the store to back up; the saved connections stay on
the `rocketride-home` volume.

Both volumes must be writable by uid 1000. The engine checks `/opt/data` at
startup and refuses to start, naming the fix, if it cannot write there, and
it checks its store the same way: it writes, reads back and deletes a small
test file, and refuses to start, naming the step that failed, if it cannot.
A new named volume takes its owner from the image, so it is writable; a host
folder needs `sudo chown -R 1000:1000 <path>` first.

## Health and upgrades

The image has a built-in healthcheck against the engine's public version
endpoint, so `docker ps` shows real health:

```bash
curl http://localhost:5565/version
```

(Use `/version`, not `/ping`: `/version` is the address that answers without
a key. Every unknown path, including `/ping`, `/health` and `/healthz`,
answers 401.)

Upgrading is pull-and-replace. The volumes keep the task data, the store and
the saved connections; the server variables a client saved (`.env`) are in
the old container and go with it, so copy them out first and into the new
container after (see [Persistence](#persistence)). Read the notes below
first, then run the whole block at once: it runs in a subshell with
`set -e`, so the first step that fails stops it, and no later step runs.

```bash
(
  set -e
  docker pull --platform linux/amd64 ghcr.io/rocketride-org/rocketride-engine:latest

  # A new, empty folder for the server variables: mkdir refuses a folder left by an earlier
  # run, so a stale .env is never restored
  mkdir rocketride-backup

  # Copy them out of the old container (.env exists once a client saved one); the old
  # container is removed only after the copy succeeded, or when it has no .env
  docker exec rocketride-engine sh -c 'test ! -e /opt/rocketride/.env' ||
    docker cp rocketride-engine:/opt/rocketride/.env rocketride-backup/.env
  docker stop -t 30 rocketride-engine
  docker rm rocketride-engine

  # The docker run command you started it with, with both volumes: replace this one with yours
  docker run -d -i --name rocketride-engine --platform linux/amd64 \
    -p 127.0.0.1:5565:5565 \
    -v rocketride-data:/opt/data \
    -v rocketride-home:/home/rocketride \
    --restart unless-stopped \
    --stop-timeout 30 \
    -e RR_APIKEY=rr_local \
    ghcr.io/rocketride-org/rocketride-engine:latest

  # Copy them into the new container, hand them to the engine's user, and restart it to read them
  if [ -f rocketride-backup/.env ]; then
    docker cp rocketride-backup/.env rocketride-engine:/opt/rocketride/.env
    docker exec -u 0 rocketride-engine chown 1000:1000 /opt/rocketride/.env
    docker restart rocketride-engine
  fi

  # Done: the folder goes, so the next upgrade can make it again
  rm -r rocketride-backup
)
```

When the block stops, what to do depends on the step that failed:

- **`docker pull`, or `mkdir`** (an earlier run left `rocketride-backup`):
  nothing was changed, and the old container still runs. Fix what the error
  names (delete or move that folder), then run the block again.
- **The copy out, `docker stop` or `docker rm`**: the old container is kept.
  Fix what the error names, start the container if it is stopped
  (`docker start rocketride-engine`), delete `rocketride-backup`, and run the
  block again.
- **`docker run`**: the old container is gone, and `rocketride-backup/.env`
  holds the only copy of the server variables: keep it. Fix what the error
  names, start the container, then run the `if` block and the `rm` line by
  hand.
- **The copy in, the `chown` or the restart**: the new container does not
  have the server variables yet. Run the `if` block and the `rm` line again
  by hand.

**Upgrading from an image that kept the saved connections in
`/opt/rocketride`.** An older engine kept `credentials.json` and
`credentials.key` in its own folder, inside the container. This engine reads
them only from `/home/rocketride/.rocketlib` and does not move them: copy
them there once, by hand, in the old container and before you remove it, so
they land on the `rocketride-home` volume. Until you do, Settings > Agent
Connections lists none:

```bash
docker exec rocketride-engine sh -c 'mkdir -p -m 700 /home/rocketride/.rocketlib && cp -p /opt/rocketride/credentials.json /opt/rocketride/credentials.key /home/rocketride/.rocketlib/'
```

If the old container was started without the `rocketride-home` volume, its
account file store and saved connections are in the container: copy the
contents of `/home/rocketride/.rocketlib` out (after the copy above, for an
image that kept them in `/opt/rocketride`) into a new, empty folder before
removing the container
(`mkdir rocketride-backup-home && docker cp rocketride-engine:/home/rocketride/.rocketlib/. rocketride-backup-home/`;
the `mkdir` fails on a folder left by an earlier backup: move or delete that one
first, so no stale file from it is restored beside the new copy)
and into the new one, started with the volume, the same way
(`docker cp rocketride-backup-home/. rocketride-engine:/home/rocketride/.rocketlib`,
then `docker exec -u 0 rocketride-engine sh -c 'chown -R 1000:1000 /home/rocketride/.rocketlib && chmod 700 /home/rocketride/.rocketlib'`,
and restart). The `chmod` matters: the engine does not read saved connections
from a `.rocketlib` folder that other users can write in.

Upgrading from an image before 4.0: the engine's own settings were renamed,
and the old names no longer work on the container.

- `-e ROCKETRIDE_APIKEY=...` becomes `-e RR_APIKEY=...`. An engine that has
  `ROCKETRIDE_APIKEY` without `RR_APIKEY` refuses to start.
- `-e ROCKETRIDE_URI=...` becomes `-e RR_MCP_ENGINE_URI=...`, if you set the
  address MCP tool calls use. It is no longer needed for an engine that runs
  its own tool calls.
- `-e ROCKETRIDE_AUTH=...` becomes `-e RR_MCP_ENGINE_AUTH=...`, if you gave the
  MCP server a credential of its own for that engine. Without it the MCP
  server uses the engine's key, `RR_APIKEY`.

Clients keep `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY`: those names are theirs.

Upgrading from an image that ran as a system user (uid 999): the existing volume
still belongs to that user, so the new engine cannot write to it and exits with
`/opt/data is not writable by uid 1000`. Hand the volume over once, before
starting the new image:

```bash
docker run --rm -v rocketride-data:/opt/data alpine chown -R 1000:1000 /opt/data
```

For a host path, run `sudo chown -R 1000:1000 <path>` instead.

## Compose

A minimal production compose file:

```yaml
services:
  engine:
    image: ghcr.io/rocketride-org/rocketride-engine:latest
    platform: linux/amd64
    stdin_open: true
    ports:
      - '127.0.0.1:5565:5565'
    volumes:
      - rocketride-data:/opt/data
      - rocketride-home:/home/rocketride
    env_file: .env # the engine's own settings: RR_APIKEY=<key>, and any other RR_* setting
    restart: unless-stopped
    stop_grace_period: 30s # a stopping engine ends its calls and stores the run logs first; the default is 10 s

volumes:
  rocketride-data:
  rocketride-home:
```

Create the `.env` beside it first, with at least `RR_APIKEY=<key>`: Compose
refuses the file while `.env` is missing, and the engine refuses to start
without a key. `docker compose pull && docker compose up -d` upgrades it; the
`rocketride-home` volume keeps the store and the saved connections, and the
server variables a client saved are in the container, so upgrade with the
block in [Health and upgrades](#health-and-upgrades), with
`docker compose pull` and `docker compose up -d` in place of its
`docker pull` and `docker run` lines, and the container's name,
`<project>-engine-1` (`docker compose ps` shows it), in place of
`rocketride-engine`.

> The repository's own `docker/docker-compose.yml` is a **development stack**:
> it builds the image from a local source build and bundles Postgres, Milvus,
> and Chroma with default passwords. Use it for hacking on RocketRide, not
> for serving it. Every port it publishes is bound to `127.0.0.1`; each
> service has a `*_BIND` variable (`POSTGRES_BIND`, `CHROMA_BIND`, ...) to
> publish it on another address, listed in `docker/.env.example`.

## Next

- [Kubernetes](/operate/self-hosting/kubernetes): the Helm chart, for
  clustered deployments.
- [Production](/operate/self-hosting/production): topology and sizing.
- [Security](/operate/security): TLS, authentication, and exposure.
