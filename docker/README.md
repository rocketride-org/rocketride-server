# Docker: RocketRide Local Development Stack

## Prerequisites

- Docker Engine >= 24.0
- Docker Compose V2 >= 2.17 (bundled with Docker Desktop or installable as a plugin)

> **Note:** `deploy.resources` limits (CPU/memory) require Docker Compose V2 ≥ 2.17
> (shipped with Engine 23.0+). Engine 24.0+ is recommended and tested. Older
> releases silently ignore resource limits.

## Quick Start

```bash
# Change into the docker directory
cd docker

# Copy the environment template, then set RR_APIKEY in .env
# (the engine in Docker refuses to start without it)
cp .env.example .env

# Start the full stack (engine + PostgreSQL + Milvus + ChromaDB)
docker compose up

# Start only the engine (and its dependencies)
docker compose up engine

# Start in detached mode
docker compose up -d
```

## Services

| Service  | Default Port | Bind variable   | Description                       |
| -------- | ------------ | --------------- | --------------------------------- |
| engine   | 5565         | `ENGINE_BIND`   | RocketRide processing engine      |
| postgres | 5432         | `POSTGRES_BIND` | PostgreSQL 16 with pgvector       |
| milvus   | 19530 / 9091 | `MILVUS_BIND`   | Milvus vector database            |
| minio    | 9000 / 9001  | `MINIO_BIND`    | MinIO object storage (for Milvus) |
| etcd     | 2379         | `ETCD_BIND`     | etcd key-value store (for Milvus) |
| chroma   | 8000         | `CHROMA_BIND`   | ChromaDB vector database          |

Every port is published on `127.0.0.1` only, so nothing in the stack is
reachable from other machines by default. The databases run with the
placeholder passwords from `.env.example` (`changeme`, `minioadmin`), and
Chroma and etcd have no authentication at all.

To expose one service deliberately, set its bind variable in `.env` to the
host address to publish on: `0.0.0.0` for every interface, or one
interface's address. For example, to reach Postgres from another machine on
the LAN:

```bash
# .env
POSTGRES_PASSWORD=<a strong password>
POSTGRES_BIND=0.0.0.0
```

Change the service's password first, and never expose Chroma or etcd beyond a
network you trust. The engine's `ENGINE_BIND` belongs behind TLS (see the
self-hosting security docs).

## Common Commands

```bash
# View logs for a specific service
docker compose logs -f engine

# Rebuild the engine image after code changes
docker compose build engine

# Stop all services
docker compose down

# Stop and remove all data volumes
docker compose down -v

# Check service health
docker compose ps
```

## Vector Store Startup Behavior

`docker compose up` starts all three vector stores (pgvector, Milvus, ChromaDB)
together. The engine blocks on `postgres` being healthy (pgvector is required),
but only waits for Milvus and ChromaDB to be _started_, not healthy. The engine
is expected to handle transient connection retries against optional vector
stores. If a node depends on Milvus or Chroma and the corresponding service is
unhealthy, the engine surfaces the error at request time rather than at boot.
To run with a single vector store, start only the services you need (for
example: `docker compose up engine postgres`).

## Development Overrides

The `docker-compose.override.yml` file is automatically applied during
development. It provides:

- **Hot-reloading** of Python nodes via a bind mount from `nodes/src/nodes/`
- **Debug logging** enabled by default
- **etcd port** (2379) forwarded to the host for debugging

To run without dev overrides (e.g., for staging-like testing):

```bash
docker compose -f docker-compose.yml up
```

## Image Versions

All Docker images are pinned to specific versions in `docker-compose.yml` to
ensure reproducible builds. Check upstream release pages periodically and update
the tags when newer stable versions are available.

## Configuration

All configurable values are set via environment variables. See `.env.example`
for the full list. Copy it to `.env` and customise as needed.

**Security note**: Default passwords in `.env.example` are placeholder values.
Change all passwords before any non-local deployment. Set `RR_APIKEY` to a random
value (`openssl rand -hex 32`); clients send the same value as `ROCKETRIDE_APIKEY`.
Each service's ports are published on its `*_BIND` address, `127.0.0.1` by
default (see [Services](#services)).

## Volumes

Named volumes persist data between restarts:

| Volume     | Used By  | Purpose              |
| ---------- | -------- | -------------------- |
| pgdata     | postgres | Database files       |
| etcddata   | etcd     | Metadata store       |
| miniodata  | minio    | Object storage       |
| milvusdata | milvus   | Vector index data    |
| chromadata | chroma   | ChromaDB persistence |

The engine has no named volume in this stack. The account file store
(`/home/rocketride/.rocketlib/store`) and the saved connections
(`/home/rocketride/.rocketlib/credentials.json` and `credentials.key`) are in
the container's home folder, and go with it whenever it is replaced: `docker compose down`, or
an `up` that recreates it after a rebuild. The task data (`/opt/data`) is an
anonymous volume: an `up` that recreates the container keeps it, but after a
`down` the next container starts with a new, empty one. That is fine for
development; to keep them, see Persistence in
`docs/public/product/operate/self-hosting/docker.md`.

## Images

| File | Built locally as | Published as | Purpose |
| ---- | ---------------- | ------------ | ------- |
| `Dockerfile.engine-base` | `rocketride/engine-base:<version>` (`container:build`), `rocketride/engine-base:local` (compose) | `ghcr.io/rocketride-org/rocketride-engine-base:<version>` | The engine from `dist/server`, its Python baseline installed, the libc++ load check. No entrypoint. |
| `Dockerfile.engine` | the compose `engine` service | `ghcr.io/rocketride-org/rocketride-engine:<version>` and `latest` | The server: engine-base plus `static/`, runs `ai/eaas.py` under tini. |
| `Dockerfile.node` | `rocketride/node:<version>` (`container:build`) | `ghcr.io/rocketride-org/rocketride-node:<version>`, never `latest` | One pipeline task: engine-base plus a warmed uv wheel cache and tiktoken's encodings; tini, no command. |
| `Dockerfile.nodebox` | `rocketride/nodebox:<version>` (`container:build-box`) | `ghcr.io/rocketride-org/rocketride-nodebox:<version>`, never `latest` | One custom node (a box): plain Python with the engine's packages and the host that runs the node; no engine and no node. |

The engine and node images are built FROM the engine-base of the same version
(`--build-arg ENGINE_BASE=...`). On Linux, `./builder container:build`
builds engine-base and the node image from the local `dist/server`. Elsewhere
`dist/server` is not a Linux engine, and the builder refuses the task before
it stages anything; on Windows, `container:build-on-wsl` (below) builds it in a
WSL checkout. The node image holds no node a run downloads: its wheel cache is
warmed for each node the server seeds, from that node's requirement files in
`dist/server/seed/nodes`, which the build reads through a build context of its
own (`--build-context seed-nodes=dist/server/seed/nodes`) and leaves out of the
image. Each node is resolved alone with the engine's own requirement files, as
a run that uses that node resolves it. The image also holds every encoding
tiktoken knows, fetched by tiktoken at build time into `TIKTOKEN_CACHE_DIR`
(`/opt/tiktoken-cache`): the chunker's token mode loads one, and so do the
OpenAI embeddings node and the chat nodes that count a prompt's tokens with
LangChain's OpenAI client, and a task's network may not reach the host
tiktoken downloads them from, `openaipublic.blob.core.windows.net`: the build
needs to reach it. `./builder container:test` builds them and checks the node image as a run gets it: with capabilities dropped the
engine is non-dumpable, every requirement file the cache was warmed from
installs from it with no network (a node's file with that node's folder mounted
where a run puts it; with a model server, which leaves torch out, the files of
a node that needs another version of one of the engine's packages or resolves
only with torch left out), tiktoken's encodings load with no network, and a uid
other than 1000 in the image's group can write what a run writes and install
(`docker/test-node-image.sh`).
That last one matters because a task runs as the engine's own uid and gid with
`--group-add 1000`, so the image keeps everything a run writes — site-packages,
`cache/`, the uv cache, `/opt/data`, `HOME` — writable by its group. Files whose
resolution needs a local inference runtime — torch, or onnxruntime, which
depends() installs as the 430 MB onnxruntime-gpu on Linux — are not warmed: the
warm step lists them, and fails the build unless the file is installed only
without a model server (`inference_allowed` in `docker/warm-wheel-cache.sh`) —
otherwise every run would download it. A node the installer refuses as a
conflict with the engine's packages is listed too; a node whose resolve fails
three times for another reason (the index out of reach) fails the build. Then it runs `nodes:test` with every task
in a container (`--runtime=docker`, see the self-hosting docs) and compares
nothing by itself: the same tests pass under both runtimes. Without a daemon the
image and test steps skip loudly; the staging steps before them (`nodes:build`,
`ai:sync`, `client-python:sync-source`) still run. A rebuild with no changes
takes seconds: the builder builds the images without a provenance
attestation, which records the build time and would give a cached engine-base
a new digest every time, so the node image built
FROM it would miss its cache.
CI runs it on Linux when the image's inputs change, and the release workflow
runs the same script on the published node image before signing it. All three
engine images and the box image are cosign-signed. The node image has no `latest` tag on
purpose: a server starts tasks only from the node image of its own version.

## Image tasks

The images have six builder tasks of their own:

| Task | Where | What it does |
| ---- | ----- | ------------ |
| `container:build` | Linux, WSL included | Builds engine-base and the node image from `dist/server`; tags `rocketride/node:<version>` and `rocketride/node:<version>-clean` and labels them with the SHA-256 of `libengine.so`. |
| `container:build-box` | Anywhere with a daemon | Builds `rocketride/nodebox:<version>` from this tree's Python sources. It needs no `dist/server`. Run it again after editing `nodebox/`, `rocketlib` or `ai`. |
| `container:test` | Linux | The image probe (`test-node-image.sh <image> dist/server/seed/nodes`), then `nodes:test --runtime=docker`. |
| `container:sync` | Windows and Linux; macOS on a pulled image, untested | Copies the Python trees of `dist/server` (`ai/`, `nodes/`, `rocketride/`, `rocketride_common/`) and the engine's Python baseline (`requirements.txt`) over `<version>-clean` and recompiles `constraints.txt` once (`Dockerfile.node-overlay`). Seconds; the binaries are never touched. |
| `container:build-on-wsl` | Windows | Runs `container:build` in a WSL checkout: `--checkout=` or `RR_WSL_CHECKOUT`, and `--distro=` or `RR_WSL_DISTRO` (default `Ubuntu-22.04`, which must be 22.04 like the image base). |
| `container:sync-from-wsl` | Windows | When WSL runs a daemon of its own, copies `<version>` and `<version>-clean` from it with `docker save \| docker load`. With Docker Desktop's WSL integration both sides see one daemon and there is nothing to copy. |

`container:sync` is the edit loop: after it, an edited `node.py` runs in the
next task under `--runtime=docker` without a full build. It always starts from
`<version>-clean`, so layers do not pile up. A file deleted from the source
stays, also after `container:build`: `ai:sync` and `nodes:sync` add and update
files in `dist/server` but do not remove them, and the image is built from
`dist/server`. Delete it there too, then run `./builder container:build`:
`container:sync` copies over `<version>-clean`, which still holds the file. Or
clear both trees with `./builder ai:clean nodes:clean` and then run
`./builder container:build`. When `<version>-clean` is missing but `<version>` is a
full build (pulled, or built before the task existed), it is tagged `-clean`
first.

The binaries — the engine, `libengine.so`, libc++ and `lib/` — come only from
`container:build`. A C++ node's library is in no image: a run downloads the
node from the rail, as it downloads a Python node. On Linux `container:sync` warns when
`dist/server/libengine.so` no longer matches the image's label; elsewhere it
reminds you that the image keeps the engine it was built with.

An updated image is a local artifact, labelled `rocketride.overlay` with `git
describe --dirty`: it is never pushed, and release images are built from
scratch in CI. `container:build-on-wsl` and `container:sync-from-wsl` are
optional and not part of the Windows pipeline.

Testing the runtimes that use this image, by the test suites and by hand, is
in [Testing the task runtimes](../docs/development/engine/task-runtimes.md).
