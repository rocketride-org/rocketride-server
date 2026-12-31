---
title: Tasks in Containers
description: 'Run each pipeline task in its own container instead of a child process on a self-hosted RocketRide engine, with --runtime=docker.'
---

# Run Each Task in Its Own Container

By default an engine runs every pipeline as a child process on its own host:
the same filesystem, network and user as the engine, one shared
`site-packages`, one memory budget. Started with `--runtime=docker`, it runs
each task in a container of its own instead, through the local Docker daemon.

Each task container gets:

- its own filesystem and network namespace
- the engine's own user: the container runs with the engine's uid and gid, so
  it reads a directory mounted into it as the engine does. Under a rootless
  daemon that user is the container's root; an engine that runs as root, or on
  Windows, runs tasks as the image's user (see
  [Files and storage](#files-and-storage))
- its own dependencies, installed into the container rather than shared
- a memory and CPU limit (`2g` and one CPU unless you change them)
- no Linux capabilities and no privilege escalation

Pipelines, their results and the protocol clients speak do not change.
`--runtime=spawn` keeps tasks as child processes. It is the default, `--saas` or not.

## What the host needs

- The `docker` CLI on the engine's `PATH`, and a daemon it can reach as the
  engine's user (`docker info` works). A daemon that runs as root gives whoever
  reaches its socket root on the host, the engine included: prefer a rootless
  daemon where you can.
- The node image of the engine's own version, `rocketride/node:<version>`.
  The engine never pulls it while a task starts; a missing image fails the
  start with a message naming the task that builds it. Build it from a Linux
  checkout with `./builder container:build`, or point `RR_DOCKER_IMAGE` at the
  published image of the same version
  (`ghcr.io/rocketride-org/rocketride-node:<version>`) after pulling it.
  Update the engine and the image together: two builds can carry one version,
  and nothing warns when they differ.

## Turn it on

```bash
./engine ai/eaas.py --runtime=docker
```

Everything else is set in the engine's environment or its `.env` file:

| Variable                 | Default                     | Effect                                                                                                                                                                                                                                                                              |
| ------------------------ | --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `RR_DOCKER_IMAGE`        | `rocketride/node:<version>` | The node image. Never `latest`: a task protocol of another version is not compatible. An image of your own must keep the default one's user, uid and gid 1000, and its entrypoint (tini) or have none.                                                                              |
| `RR_DOCKER_PUBLISH`      | `auto`                      | `true` dials a port published on `127.0.0.1`, `false` dials the container's IP; `auto` decides from the daemon (below).                                                                                                                                                             |
| `RR_DOCKER_MEMORY`       | `2g`; custom nodes `1g`     | Memory limit per task.                                                                                                                                                                                                                                                              |
| `RR_DOCKER_CPUS`         | `1`                         | CPU limit per task.                                                                                                                                                                                                                                                                 |
| `RR_DOCKER_PIDS_LIMIT`   | `4096`                      | Processes and threads per task, so that one task cannot use up the host's process table and stop the others.                                                                                                                                                                        |
| `RR_DOCKER_MAX_LIFETIME` | none; custom nodes `86400`  | Seconds a task may run before it is ended; `0` for no limit.                                                                                                                                                                                                                        |
| `RR_DOCKER_NETWORK`      | `bridge`                    | The Docker network tasks join. `host`, `none` and `container:<name>` are refused: each task needs a network of its own.                                                                                                                                                             |
| `RR_DOCKER_MODELS`       | none                        | A host directory of model files, mounted read-only at `/models`, with `HF_HOME` pointing there. The daemon must find it at the same path: one it does not find is created on its host, empty.                                                                                       |
| `RR_DOCKER_MOUNTS`       | none                        | Comma-separated names of variables that name host directories a task needs; each is mounted read-only at `/opt/mounts/<name>`, and the variable points there inside the container. The node tests use it for their mocks.                                                           |
| `RR_DOCKER_LOG_DRIVER`   | `none`                      | The containers' log driver. Task output always reaches the engine; `json-file` also makes `docker logs` work while a task runs.                                                                                                                                                     |
| `RR_DOCKER_INSTANCE`     | `<hostname>:<engine port>`  | Labels the engine's containers. It must stay the same across restarts so the engine can remove containers an earlier run left behind.                                                                                                                                               |
| `RR_DOCKER_UV_OFFLINE`   | `false`                     | `false`: a task asks the package index which versions to use and downloads only what the image's wheel cache does not hold. `true` starts each task with `UV_OFFLINE=1`, for a host with no route to an index: the task uses the cache alone (see [Node packages](#node-packages)). |

To run only some pipelines in containers, leave `--runtime` out and set
`RR_CUSTOM_NODE_RUNTIME` to `docker` or `k8s`: a pipeline that names a
published custom node then runs in a container of that runtime, and every
other pipeline stays a child process. A pipeline whose custom nodes can all run
alone stays a child process too, with each node in a
[container of its own](#custom-nodes-in-containers-of-their-own). If the container cannot start, the
pipeline is refused. Unset, custom nodes run as child processes, as before.
Set it when other people publish nodes on your server. An
engine started with `--saas` refuses them while it is unset, and runs at most
`RR_CUSTOM_NODE_MAX` task containers with custom nodes at once (10 by default); a
pipeline whose nodes all run in containers of their own takes none of them.

A container that runs published custom nodes has defaults of its own, the ones
marked "custom nodes" in the tables here; a value you set holds for every task.
It has less memory, and the document parser's Java gets a heap of 45% of it
where that is under the 5000 MB it has otherwise. It
is ended after 24 hours, whatever it is doing: a listener then starts again by
itself, and a shared pipeline with its next request. `RR_DOCKER_MAX_LIFETIME`
(`RR_K8S_MAX_LIFETIME`) sets another limit for every task, in seconds; `0` is no
limit, for bots that must never be interrupted. Docker has no disk limit for a container; under Kubernetes it is
2 GiB.

A custom node can also run in a small container of its own, one for each caller,
while its pipeline stays in the engine. `RR_NODE_BOX_MAX` (20 by default) is how
many of those callers hold at once on a server; one more is refused
until another has ended. An empty one kept waiting (`RR_NODE_BOX_READY`) takes
no place until a caller takes it. One that has ended keeps its place while the
runtime could not yet remove its container, so the server never runs more than
that many. The CPU such a container uses is added to its caller's run.

The engine's log has one line, beginning `[custom-node] event=`, for each end of
a pipeline that runs its custom nodes itself (`ended`, with a `reason`) and for each start
refused because every place is taken (`refused`). An engine started with
`--saas` also writes `started` at each start, with the places in use, and
`stopped` when it ends a run it no longer allows. A node's own container writes
`box_started` and `box_ended`.

Started from the command line, as above, the engine reads these settings only
from the variables. A program that starts the engine itself, by calling
`run(config)` in `ai/eaas.py`, can also set them under a `docker` key of that
`config`, named as the variables are without `RR_DOCKER_` and in lower case
(`image`, `memory` and so on). A value there wins over the variable.

## How the engine reaches a task

Inside every container the task listens on port 5570. With
`RR_DOCKER_PUBLISH=auto`, an engine on the Linux host of a rootful Docker
Engine dials the container's IP. Elsewhere it publishes that port on
`127.0.0.1` and dials the published port: on Docker Desktop, whose containers
live in a VM, under a rootless daemon, whose containers live in a network
namespace of their own, and from macOS or Windows. `true` and `false` choose
one way or the other wherever the engine runs. The task authenticates the
engine with a per-run token either way.

The daemon must run on the engine's own host. The engine refuses one that
`DOCKER_HOST` or the current docker context places on another host: a port
published there is out of its reach, and a mount would name that host's files.

An engine that itself runs in a container, driving the host's daemon through
its socket, reaches a task only over a Docker network both share: set
`RR_DOCKER_PUBLISH=false` and `RR_DOCKER_NETWORK` to a network the engine's
container is attached to. A published port is on the daemon's host, not in the
engine's container.

## Services on the host

Inside a container, `127.0.0.1` is the container itself. A loopback address in
`--modelserver` is therefore rewritten to `host.docker.internal`, which every
task container can resolve. That is `localhost` and the names under it
(`models.localhost`), with or without a trailing dot, any `127.x.y.z` address
in every spelling the C library reads (`127.1`, `0x7f000001`, `2130706433`),
`[::1]`, the unspecified `0.0.0.0` and `[::]`, and these IPv4 addresses
written as IPv6 (`[::ffff:127.0.0.1]`). Another host name is not resolved
first, so one your hosts file maps to `127.0.0.1` stays as it is.

- On Docker Desktop that name reaches services listening on the host's
  loopback.
- On a local Linux Engine it is the bridge gateway, so a model server or
  PostgreSQL listening only on `127.0.0.1` is unreachable from a task. Make it
  listen on the bridge address as well, and for PostgreSQL allow the bridge
  subnet in `pg_hba.conf`.

## Environment

A task container gets the variables a child process would get (see
[Security](/operate/security)), except the ones that describe the engine's
host: `PATH`, the home names (`HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`,
`APPDATA`, `LOCALAPPDATA`, `XDG_*`), the Windows system folders
(`PROGRAMFILES`, `PROGRAMDATA`, `PUBLIC` and their kin), temporary and
certificate paths, Python's own paths (`PYTHONPATH`, `PYTHONUSERBASE`,
`PYTHONSTARTUP` and their kin), uv's and pip's folders, logs, config and
certificate files (`UV_CACHE_DIR`, `UV_TOOL_DIR`, `UV_PYTHON_INSTALL_DIR`,
`UV_CONFIG_FILE`, `PIP_CACHE_DIR`, `PIP_TARGET`, `PIP_CERT` and their kin), the
engine's crash-reporting overrides (`RR_CRASHPAD_HANDLER`,
`RR_CRASHDB_DIR`), the model and data caches (`HF_HOME`,
`HF_HUB_CACHE`, `TRANSFORMERS_CACHE`, `TORCH_HOME`, `NLTK_DATA`,
`EASYOCR_MODULE_PATH` and EasyOCR's fallback `MODULE_PATH`, `DOCTR_CACHE_DIR`
and their kin), torch's debug and log output (`TORCH_COMPILE_DEBUG_DIR`,
`TORCH_LOGS_OUT`, `TORCH_TRACE` and their kin), the CUDA toolkit's folders
(`CUDA_HOME`, `CUDA_PATH`, `CUDA_PATH_V*`, `CUDA_CACHE_PATH`) and similar. A
package index or find-links location (`PIP_INDEX_URL`, `PIP_FIND_LINKS`,
`UV_INDEX`, `UV_FIND_LINKS`) and the requirement and constraint files
(`PIP_REQUIREMENT`, `PIP_CONSTRAINT`, `UV_CONSTRAINT` and their kin) pass as
they are, since their value may be a URL; a host directory among them reaches
the task only when `RR_DOCKER_MOUNTS` or `RR_K8S_MOUNTS` names it. The task
keeps the image's own home, new with each container. A task whose
`RR_DOCKER_MOUNTS` or `RR_K8S_MOUNTS` names one of the variables that stay out
is not started. Values reach the container by name, never on a command line.
A task gets `UV_OFFLINE=1` only when `RR_DOCKER_UV_OFFLINE` or
`RR_K8S_UV_OFFLINE` is `true` (see [Node packages](#node-packages)): uv then
asks no index, so what an index or find-links URL named here would serve must
already be in its cache. Otherwise it gets `UV_OFFLINE` only if the engine
passes one. It never gets the engine's `UV_NO_CACHE`: the image's cache is
there to save it downloads.

Every variable a task gets is visible to anyone who can run `docker inspect` on
its container. Treat access to the Docker daemon as access to those values.
This launch's egress token is not among them: as for a child process, the
engine writes it to the task's standard input once the container has started,
so neither the container's settings nor its task file hold it.

## Node packages

The node image holds a cache of the wheels its nodes need (`/opt/uv-cache`),
not the packages installed. The image build fills it one node at a time: the
packages the engine itself installs, then, for each node, what a task that
uses that node alone installs. The local inference runtimes, torch and
onnxruntime, are not in it.

A task works out the versions of the packages its own nodes need as it starts,
before it loads anything. What a node adds is installed into a folder of the
task's own when the node asks for it.
The image ships the versions of the engine's own packages worked out, and a
node is installed under them. A node that needs another version of one of
those packages gets that version in the task's own folder, for that task
alone; when the server runs without `--modelserver`, working that out takes
the network, since the engine's own packages, torch among them, are then
worked out again with it. Two nodes of one pipeline that cannot be
installed together are refused, by name.

By default a task asks the package index which versions to use, and downloads
only what the cache does not hold. A requirement with no pinned version
therefore gets the current release, a security fix included, and not the one
the image was built with. The cache is there to save downloads, not to decide
versions. The index is PyPI, or the one the engine passes the task (see
[Environment](#environment)); a run that names a published node gets the
engine's index only when `RR_SUBPROCESS_ENV` lists its name exactly. A task
needs a route to that index: without one, its installs fail.

For an installation with no route to an index, set `RR_DOCKER_UV_OFFLINE` (or
`RR_K8S_UV_OFFLINE`) to `true`. Each task then starts with `UV_OFFLINE=1` and
uses the cache alone: uv asks no index, and the versions are the ones the
image was built with. When the cache cannot serve a step (two nodes that
together need another version of a package than either needs alone, a node
that needs another version of one of the engine's packages when the server
runs without `--modelserver`, or a published node whose packages the image
never held), the task runs that step again with the network, and fails that
step if it has no route to an index. With `--modelserver` torch is never
installed, and such a node's step leaves it out and resolves from the cache.

`UV_OFFLINE` is uv's setting, not a network control: code in a task that calls
pip, or clears the variable, still reaches whatever the network allows.

The cache was filled from PyPI, and with `UV_OFFLINE=1` uv looks only in the
cache of the index it uses. So with the setting `true`, no task starts while
the engine's environment sets `UV_INDEX_URL` or `UV_DEFAULT_INDEX` to another
index than PyPI's own `https://pypi.org/simple` (spelled exactly so): the
engine logs that the task runtime is not ready, each task start fails with an
error naming the variable, and containers an earlier run left behind stay
until the engine starts with a setting it can use. Set the setting back to
`false` to have tasks download from that index; where a program that starts
the engine itself sets `uv_offline` under the `docker` (or `k8s`) key of its
`config`, set it there, since it wins over the variable. Or remove the index
variable. An index added to PyPI's (`UV_EXTRA_INDEX_URL`, `UV_INDEX`) and
`UV_FIND_LINKS` leave installs from the cache working. With the default,
`false`, none of this applies: a task asks whichever index the engine passes
it.

An image of your own (`RR_DOCKER_IMAGE`, `RR_K8S_IMAGE`) is quicker with such a
cache too, holding its nodes' packages at the image's `UV_CACHE_DIR`; without
one, every task downloads its packages.

The cache leaves out the local inference runtimes, torch and onnxruntime: a
task is meant to run its models on a model server (`--modelserver`). Without
one, these nodes run their model in the task and need those packages:
`anonymize`, `audio_transcribe`, `audio_tts`, `background_removal`,
`caption`, `depth_estimate`, `detect`, `detect_segment`, `embedding_image`,
`embedding_transformer`, `embedding_video`, `face_detection`, `ner`, `ocr`
and `pose_estimation`. The cache cannot serve them, so the task downloads
them: torch alone is several gigabytes, downloaded again by every task. A task
with no route to an index fails to load such a node. Give such tasks a model
server.

## Files and storage

The task file is streamed into the container and goes with it; the engine
writes no copy to disk. Nothing copies nodes in: the run downloads the
packaged nodes its pipeline names from the engine, over its own connection to
it, after it starts, and unpacks them into the container's `nodes/` directory.

Pipelines that use the file-system tool (`tool_filesystem`), or the skills
tool (`tool_skills`) with a skills folder, reach the account's file store
through the engine, over the task's own connection to it, as a child process
does: nothing of the store is mounted into the container, and the store's
address and `RR_STORE_SECRET_KEY` stay in the engine (see
[Security](/operate/security)). A store with no key pair in
`RR_STORE_SECRET_KEY` takes its keys from `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY` in the engine. A task, in a container as in a child
process, gets an `AWS_*` variable only when `RR_SUBPROCESS_ENV` opts it in on
a self-hosted engine, and never on a hosted one. That is what the engine
passes: a Kubernetes cluster can add variables of its own to a task's pod
(see [What the cluster needs](#what-the-cluster-needs)).

The daemon must find the directories `RR_DOCKER_MOUNTS` names at the same
paths, as it does when the engine runs on the daemon's host, which is how the
node tests use them for their mocks. A directory the daemon does not find is
created on its host, empty, and the task sees an empty mount.

A task reads them as the user it runs as (the image's user for an engine that
runs as root, or on Windows), so that user must be able to read them. A
variable a child process would not get (see [Security](/operate/security)) is
skipped: list it in `RR_SUBPROCESS_ENV` as well. On Docker Engine older than
25.0, or on Linux kernels older than 5.12, Docker leaves a mount inside such a
directory writable, so name none that has mounts inside it. The same holds for
the `RR_DOCKER_MODELS` directory.

## Custom nodes in containers of their own

With `RR_CUSTOM_NODE_RUNTIME=docker` or `k8s`, the server starts a small container, a box, for each custom node of a
pipeline. It uses the same daemon or cluster as the tasks and an image of its own, `rocketride/nodebox:<version>`,
which holds Python and no engine. Get it as you get the node image: pull
`ghcr.io/rocketride-org/rocketride-nodebox:<version>` and tag it `rocketride/nodebox:<version>`, or run
`./builder container:build-box`.

A node runs in a box once it is uploaded after this was set. One uploaded before, and one that cannot run alone, runs
with its whole pipeline in a task container, and the other published nodes of that pipeline run there with it: a
pipeline uses boxes only where every published node it names can. So keep the node image too. After a server upgrade that changes the
packages of the box image, a node with packages runs that way as well until it is uploaded again; the engine's log
names each such version once. The container that prepares a node's packages during the upload needs its own route to the
package index.

A node that loads a model does not run in a box: it runs with its whole pipeline in a task container. Without a model
server (`--modelserver`), each start of that container installs torch before the node loads, which takes minutes, and
the model runs on the CPU within the task's memory limit. Give such a pipeline a model server, with which the task
installs no torch and the model's memory is the model server's, or an image of your own (`RR_DOCKER_IMAGE`) that
already holds torch. Without a model server a larger model needs the memory limit raised (`RR_DOCKER_MEMORY` on Docker,
`1g` for custom nodes unless you set it): a task that is ended for memory ends as `Ran out of memory`. A node should
name `transformers` and `torch` without a version, or with the engine's own: one that pins another version cannot be
installed beside the engine's, and its pipeline is refused when it starts.

A box runs without root, capabilities or privilege escalation. Its root folder is read-only, and `/scratch` is the one
folder it can write to; `/tmp` and `/var/tmp` are links to it. Docker keeps that folder in memory, so a box's memory limit there is
`RR_NODE_BOX_MEMORY` plus `RR_NODE_BOX_SCRATCH`; Kubernetes keeps it on the machine's disk.

| Variable                         | Default                        | Effect                                                                                                                                                                                                |
| -------------------------------- | ------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `RR_NODE_BOX_IMAGE`              | `rocketride/nodebox:<version>` | The image. Use one built from the engine's own version: nothing checks it. It is not pulled under docker, nor under Kubernetes when it has the default's name.                                        |
| `RR_NODE_BOX_MEMORY`             | `1g`                           | Memory limit of a box.                                                                                                                                                                                |
| `RR_NODE_BOX_CPUS`               | `1`                            | CPU limit of a box.                                                                                                                                                                                   |
| `RR_NODE_BOX_PIDS`               | `1024`                         | Processes and threads of a box.                                                                                                                                                                       |
| `RR_NODE_BOX_SCRATCH`            | `1g`                           | Size of `/scratch`, where the node's packages and temporary files go.                                                                                                                                 |
| `RR_NODE_BOX_START_TIMEOUT`      | `180`                          | Seconds a box may take to run before its start fails.                                                                                                                                                 |
| `RR_NODE_BOX_MAX_LIFETIME`       | `14400`                        | Seconds a box may live, besides the time it waited for a caller.                                                                                                                                      |
| `RR_NODE_BOX_IDLE`               | `60`                           | Seconds a box is kept after its last open request. The next request starts a new one.                                                                                                                 |
| `RR_NODE_BOX_READY`              | `0`, `3` with `--saas`         | Empty boxes kept waiting, so that a first request does not wait for a start. Each one is used once and replaced. Never more than `RR_NODE_BOX_MAX`, and besides the boxes that callers hold.          |
| `RR_NODE_BOX_READY_SECONDS`      | `600`                          | Seconds an empty box waits before it ends. Its replacement starts at 80% of that time, so up to twice `RR_NODE_BOX_READY` wait together for the rest of it.                                           |
| `RR_NODE_BOX_MAX_OUTPUT`         | `33554432`                     | Bytes of one message a box may send the engine. A larger one fails its request.                                                                                                                       |
| `RR_NODE_BOX_MAX_REQUEST_OUTPUT` | `33554432`                     | Bytes one request may take out of a box in all, counted again from each object it opens. More fails that request: the engine holds what a node sends it.                                              |
| `RR_NODE_BOX_LOG_BYTES`          | `262144`                       | Bytes of a box's output kept in the run's log. It crosses the box's link, so neither `docker logs` nor a pod's log holds what a node printed.                                                         |
| `RR_NODE_BOX_NAMESPACE`          | `RR_K8S_NAMESPACE`             | Kubernetes: the namespace of the boxes. It needs the permissions the tasks' one does. With the key service it must be the tasks' namespace.                                                           |
| `RR_NODE_BOX_FARGATE`            | `0`                            | Kubernetes: `1` where the namespace runs on EKS Fargate. A box then requests exactly its limits, and the `RR_K8S_NODE*`, `RR_K8S_TOLERATIONS` and `RR_K8S_RUNTIME_CLASS` settings do not apply to it. |

A setting the runtime cannot use, such as a memory size, stops the custom nodes and nothing else. A count or a number
of seconds or bytes that cannot be read counts as unset, except `RR_NODE_BOX_START_TIMEOUT`, `RR_NODE_BOX_PIDS`,
`RR_NODE_BOX_MAX_LIFETIME` and `RR_NODE_BOX_READY_SECONDS`: a value there that cannot be read, or a `0` in any but the
last, stops the custom nodes. A `0` in `RR_NODE_BOX_MAX_OUTPUT` or `RR_NODE_BOX_MAX_REQUEST_OUTPUT` counts as unset.
The key service is the container a hosted engine's pod runs `kubectl` through; see
[The key service](https://github.com/rocketride-org/rocketride-server/blob/develop/docs/development/engine/task-runtimes.md#the-key-service).

A box runs 32 calls at once (`RR_NODE_BOX_CALLS`), and further calls wait for a turn. 16 calls of one caller's node
wait as long as it takes. Calls beyond those 48 wait while the box goes on: once it has neither begun nor ended a call
for 3 seconds, they are refused as busy. A request that comes while its box starts waits the same way: 48 wait for the
start as long as it takes, and the rest for 3 seconds.

Each call that runs or waits holds one of the engine's 64 threads, which every pipeline in it shares. The custom nodes
of one account hold at most 48 of them as long as it takes, so its nodes that hang leave the other callers their
threads. A call that goes through several custom nodes of one pipeline holds one thread. While the 48 are taken, a
further call of that account to any of its custom nodes is refused as busy, at the latest 3 seconds after its box
last began or ended a call. Where callers have no account, the 48 are for all the custom nodes of the engine. The 48
are fixed: with `RR_NODE_BOX_CALLS` above 32, fewer than 16 calls wait as long as it takes.

32 calls at once need memory for 32: size `RR_NODE_BOX_MEMORY` for the node's largest input times the calls that
arrive together, or lower `RR_NODE_BOX_CALLS`. A box that runs out of memory ends, and every call in it fails.

The server and the engine hold what a node sends them, more than once while it is passed on, for each of the 48
threads an account's custom nodes may hold: a call takes several times the size of its answer while it runs. Raise `RR_NODE_BOX_MAX_OUTPUT` and `RR_NODE_BOX_MAX_REQUEST_OUTPUT` together,
for nodes that answer with larger files, only as far as the server's memory allows.

One call carries at most 2,000,000 values, nested no deeper than about 200 levels, in either direction. A call with
more is refused before it is sent and the box goes on: send a large list in several calls.

A node's packages are built for x86-64. On an ARM server a node with a compiled package runs with its whole pipeline.

A call that neither answers nor calls the engine for 600 seconds is taken as stuck (`RR_NODE_BOX_QUIET`), and so is
one that takes over 3600 seconds in all (`RR_NODE_BOX_LONGEST`). Its request fails and later requests get a new box;
the other calls in the old one have 120 seconds to finish (`RR_NODE_BOX_DRAIN`).

A box's CPU is read from its container's own count. One that ends by itself, or whose last reading does not come, is
counted at its whole CPU limit for the seconds since it was last read: about one under docker, up to 5 under
Kubernetes. No reading counts more than that limit allows.

The server connects to port 9000 of a box. Where pods cannot reach each other freely, allow that port from the server.

## Logs and cleanup

Task output always reaches the engine and its clients as it does today. With
the default log driver, `docker logs` shows nothing.

Each container is removed when its task ends. When the engine starts, it
removes containers labelled with its `RR_DOCKER_INSTANCE` that an earlier run
left behind.

A container Docker does not remove, or does not remove in time, is named in a
warning, and the engine keeps trying, about once a minute, until it is gone. A
port the container was published on stays taken until then. Every five minutes
the engine also removes the task containers on its Docker host, its own and
those of other engines, that were created more than ten minutes ago and do not
run: Docker can create one after the start that asked for it has already failed.

## When a task ends without reporting it

A task that a crash signal or `SIGKILL` ends before it can report its end (the
kernel's out-of-memory killer, `docker kill`, a crash past the engine's
handlers) ends as `Stopped unexpectedly`, with the signal in its console, as
without containers. Its container's exit code says which: 128 plus the signal's
number on Linux, which the engine reads whatever its own platform, and which
stays on record (137 for `SIGKILL`, 134 for `SIGABRT`). When docker saw the
kernel's out-of-memory killer end the container (its `oom` event), or the pod's
container ended as `OOMKilled`, the task ends as `Ran out of memory`, and the
console says so:

```text
Unexpected termination: SIGKILL (code 9): the kernel's out-of-memory killer ended the task (OOMKilled)
```

## Known limits

- No GPU reaches a task container, so a node that would compute on a local GPU
  runs on the CPU, and only where the task can download torch (see
  [Node packages](#node-packages)). Use a model server for GPU work.
- A node that reads or writes the engine host's own files, Local File System
  (`filesys`) and Local Text Output (`local_text_output`), refuses the start
  of a task in a container or a pod, naming the node: there it would see only
  the task's own files, which go with the container. Run such a pipeline on an
  engine that runs its tasks as child processes (`--runtime=spawn`, the
  default).
- A task runs the nodes in the image and the nodes its run downloads from the
  engine: each node its pipeline names, at the version the engine serves the
  run's owner. A node of the node sources the engine was started with
  (`--nodes=<folder>`) is not available in a task container; publish it to
  the engine (`rocketride deploy add <node>.rrnode --kind node --deploy-to @me`,
  or another audience) instead. That works for a Python node packed as a
  `.rrnode` the upload accepts (one folder named after the node, its
  `services.json`, an `IInstance`, package requirements by name only). A C++
  node cannot be uploaded: it runs only on the engine's host, from the node
  sources or the engine's own build. A
  node folder written by hand into the engine's own `nodes/` directory is
  never loaded by a task container. A task on the engine's host does read
  one that is named like a node it is served, in place of the served
  version, so keep that directory to what the engine puts there.
- A task's crash dump stays in its container. When the engine runs with
  `--dumps`, a task that crashes writes one and its console names the file,
  but the container is removed when the task ends, and the dump with it.
- A task that a signal ended keeps its container's exit code, 128 plus the
  signal's number (137 for `SIGKILL`), where a task without containers records
  the negative number (-9). A node whose own code ends the process with such a
  code, `os._exit(137)` for example, reads as that signal
  ([above](#when-a-task-ends-without-reporting-it)).
- Under docker the out-of-memory words are best-effort: the engine asks for the
  container's `oom` event once, for at most 2 seconds, by its own clock. A query
  that fails or times out, or a daemon whose clock is off from the engine's (as
  a VM's can be after its host slept), leaves them out of the console; the task
  still ends as `Stopped unexpectedly` with `SIGKILL (code 9)`.
- A task whose input closes stops at once (`--autoterm`): its input is the
  `docker start -a -i` or `kubectl attach -i` process, which ends when the
  engine ends, and the task does not run on without the engine. It ends as
  `Stopped unexpectedly`, with what happened in its console. A node whose own
  code ends the process with exit code 0 reads the same. A drop of the task's
  data connection alone is dialled again, and the task runs on.
- A stop that the daemon refuses or does not answer gives up about 40 s after
  it was asked for, with a warning. The task runs on until it ends; meanwhile a
  start of the same listener, poller or scan is refused
  (`TASK_ENGINE_UNAVAILABLE`, reason `stopping`), and a later stop signals it
  again. Under k8s a kill also closes the task's input, so a task ends without
  the `delete` right on pods.
- When the engine itself is told to stop (`SIGTERM`, Ctrl+C), it cancels the
  starts still under way and removes their containers, or under k8s their Jobs,
  so a pod in `Pending` does not hold the stop for `RR_K8S_START_TIMEOUT`. It
  starts no more tasks, waits up to 15 s for the other open calls, then cancels
  them, and takes up to about 10 s to store the ends of the live runs' logs.
  Give it 30 s before a kill: Kubernetes does by default
  (`terminationGracePeriodSeconds`), Docker waits only 10 s unless told
  otherwise (`docker stop -t 30`, `stop_grace_period: 30s` in a compose file).
  Give it more where Docker or the cluster is slow to answer: undoing a start
  waits for that answer.
  An engine killed sooner can leave a container or a Job behind, and logs
  without their last lines. So can Docker, the cluster or the log store when
  it refuses a request during the stop.
- Task containers can reach whatever the Docker network allows. Restrict
  egress on the host if tasks must not reach your internal network. If other
  people publish nodes on your server and the engine runs on the host, give
  tasks a network of their own without traffic between containers. Not for an
  engine that itself runs in a container: it reaches its tasks over that
  network (see [How the engine reaches a task](#how-the-engine-reaches-a-task)).

  ```bash
  docker network create --opt com.docker.network.bridge.enable_icc=false rocketride-tasks
  export RR_DOCKER_NETWORK=rocketride-tasks
  ```

  On Docker Desktop they can also reach services on the host's loopback, the
  engine's own port included.

- A task in a container or a pod gets the
  [outbound proxy and CA bundle](/operate/self-hosting/production#outbound-proxy-and-ca-bundle)
  as a spawned task does: the two variables are in its environment, and the CA
  file is copied into a container, or sent to a pod, with the task. The copy
  belongs to the user the task runs as, with mode 0600, and ends with the
  container; your own file is not changed.
- tiktoken's encodings are in the node image (`TIKTOKEN_CACHE_DIR`,
  `/opt/tiktoken-cache`), so a task does not download them: the chunker's
  token mode loads one, and so do the OpenAI embeddings node and the chat
  nodes that count a prompt's tokens with LangChain's OpenAI client before
  they send it (OpenAI, DeepSeek, Ollama, xAI and others). tiktoken would fetch them from
  `openaipublic.blob.core.windows.net` without the outbound proxy. The engine
  host's `TIKTOKEN_CACHE_DIR` does not reach a task.

## Tasks as Kubernetes Jobs

Started with `--runtime=k8s`, the engine runs each task as a Kubernetes Job of
one pod instead of a container, through the `kubectl` CLI. This runtime was
built to compare with the docker one on the same work. It is never a default,
and it does less: see [How it differs from docker](#how-it-differs-from-docker).

A task's pod gets what a task container gets: its own filesystem and network
namespace, its own dependencies, a memory and CPU limit, no Linux capabilities
and no privilege escalation. It runs as uid and gid 1000, the node image's
user, without a token for the cluster's API, and fits a namespace that
enforces the `restricted` Pod Security Standard.

### What the cluster needs

- The `kubectl` CLI on the engine's `PATH`, and a cluster it reaches: through a
  kubeconfig context (`RR_K8S_CONTEXT`, else the current one), or the cluster
  the engine itself runs in.
- A namespace for the tasks, `rocketride-tasks` unless you name another. The
  engine does not create it. Give it to one engine: the engine knows its pods
  by their labels, so whoever can create pods there can pose as a task's pod,
  and get what a task gets: its task file, its environment, the egress token
  written to its input as it starts, and its requests, with the files and state they reach through the engine.
- No cloud identity on that namespace's `default` ServiceAccount, the one
  every task's pod runs as. The cluster adds it to each pod, whatever the
  engine passes: on EKS, a role on that account (an
  `eks.amazonaws.com/role-arn` annotation or a Pod Identity association)
  gives every task `AWS_*` variables and a token file for that role. Every
  pod also gets `KUBERNETES_SERVICE_HOST` and `KUBERNETES_SERVICE_PORT`, the
  address of the cluster's API, without a token for it.
- The node image of the engine's own version where the cluster's nodes get
  their images from. `rocketride/node:<version>` is never pulled:
  no registry of the project publishes that name, so it has to be on the node
  already, as with `RR_K8S_IMAGE_PULL_POLICY=Never`; a missing image fails the
  start with a message saying so.
- These permissions in that namespace, for the account `kubectl` uses:

| Resource                  | Verbs                            | For                                                                                                                                                                                     |
| ------------------------- | -------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `jobs` (`batch`)          | `create`, `list`, `delete`       | A Job per task.                                                                                                                                                                         |
| `pods`                    | `get`, `list`, `watch`, `delete` | Following a task's pod, stopping it, and removing abandoned ones.                                                                                                                       |
| `pods/attach`             | `create`, `get`                  | The task's input and output.                                                                                                                                                            |
| `pods/exec`               | `create`, `get`                  | Optional, and a strong right (see the readings below): the task's own CPU total, for billing its last seconds, and a custom node's container's, so that a short run is counted exactly. |
| `pods/portforward`        | `create`, `get`                  | Tasks dialled through a forwarded port: `RR_K8S_REACH=forward`, or `auto` with the engine outside the cluster (below).                                                                  |
| `pods` (`metrics.k8s.io`) | `list`                           | CPU and memory readings: required on a hosted engine (`--saas`), optional elsewhere.                                                                                                    |

### Start the engine with it

```bash
./engine ai/eaas.py --runtime=k8s
```

Everything else is set in the engine's environment or its `.env` file:

| Variable                                      | Default                                            | Effect                                                                                                                                                                                                                                                                                                  |
| --------------------------------------------- | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `RR_K8S_NAMESPACE`                            | `rocketride-tasks`                                 | The namespace the Jobs are created in.                                                                                                                                                                                                                                                                  |
| `RR_K8S_CONTEXT`                              | the current context                                | The kubeconfig context. Leave it unset for an engine that runs in the cluster.                                                                                                                                                                                                                          |
| `RR_K8S_IMAGE`                                | `rocketride/node:<version>`                        | The node image. Never `latest`: a task protocol of another version is not compatible.                                                                                                                                                                                                                   |
| `RR_K8S_IMAGE_PULL_POLICY`                    | `Never` for `rocketride/node`, else `IfNotPresent` | `Always`, `IfNotPresent` or `Never`. By default an image of another name is pulled when the node lacks it.                                                                                                                                                                                              |
| `RR_K8S_MEMORY`, `RR_K8S_CPUS`                | `2Gi`, `1`; custom nodes `1Gi`, `1`                | Memory and CPU limit per task.                                                                                                                                                                                                                                                                          |
| `RR_K8S_MAX_LIFETIME`                         | none; custom nodes `86400`                         | Seconds a task may run before it is ended; `0` for no limit.                                                                                                                                                                                                                                            |
| `RR_K8S_MEMORY_REQUEST`, `RR_K8S_CPU_REQUEST` | `256Mi`, `100m`                                    | What the cluster reserves for each task.                                                                                                                                                                                                                                                                |
| `RR_K8S_EPHEMERAL_STORAGE`                    | none; custom nodes `2Gi`                           | Disk limit per task, reserved on the machine as well: installed packages and temporary files, not the image. Where it is none, the namespace's own limits apply.                                                                                                                                        |
| `RR_K8S_PIDS_LIMIT`                           | none                                               | Processes and threads per task. Set, each task also runs as a user number of its own (100000 and up, the group stays 1000), because the kernel counts them per user of the node.                                                                                                                        |
| `RR_K8S_REACH`                                | `auto`                                             | `pod` dials the pod's IP, `forward` dials a port forwarded to `127.0.0.1`; `auto` decides from where the engine runs (below).                                                                                                                                                                           |
| `RR_K8S_HOST_ALIAS`                           | none                                               | The name pods reach the engine's host by (see [How it differs from docker](#how-it-differs-from-docker)).                                                                                                                                                                                               |
| `RR_K8S_MOUNTS`                               | none                                               | Comma-separated names of variables that name host directories a task needs; each is copied into the pod at `/opt/data/mounts/<name>` without its symbolic links, 16 MiB in all at most, and the variable points there. The node tests use it for their mocks.                                           |
| `RR_K8S_INSTANCE`                             | `<hostname>-<engine port>`                         | Labels the engine's Jobs. It must stay the same across restarts so the engine can remove Jobs an earlier run left behind.                                                                                                                                                                               |
| `RR_K8S_NODE_SELECTOR`                        | none                                               | `key=value[,key=value]`: the node labels a task's pod asks for.                                                                                                                                                                                                                                         |
| `RR_K8S_TOLERATIONS`                          | none                                               | A JSON list of tolerations, as a pod spec holds them.                                                                                                                                                                                                                                                   |
| `RR_K8S_POD_ANNOTATIONS`                      | the two [below](#node-autoscaling)                 | A JSON object of strings: annotations for each task's pod, added to the default ones; a default one named here takes the value given here. `rocketride.start-timeout` is always the engine's own.                                                                                                       |
| `RR_K8S_NODE`                                 | none                                               | The node tasks run on; `same` is the engine's own, read from `NODE_NAME`.                                                                                                                                                                                                                               |
| `RR_K8S_RUNTIME_CLASS`                        | none                                               | The pods' runtime class.                                                                                                                                                                                                                                                                                |
| `RR_K8S_START_TIMEOUT`                        | `120`                                              | Seconds a task's pod may take to run before the start fails.                                                                                                                                                                                                                                            |
| `RR_K8S_TTL`                                  | `600`                                              | Seconds the cluster keeps a finished Job the engine did not remove itself.                                                                                                                                                                                                                              |
| `RR_K8S_UV_OFFLINE`                           | `false`                                            | As `RR_DOCKER_UV_OFFLINE` under docker: by default a task's pod asks the package index which versions to use and downloads only what the image's wheel cache does not hold; `true` starts each task with `UV_OFFLINE=1`, for a cluster with no route to an index (see [Node packages](#node-packages)). |

Started from the command line, as above, the engine reads these settings only
from the variables. A program that starts the engine itself, by calling
`run(config)` in `ai/eaas.py`, can also set them under a `k8s` key of that
`config`, named as the variables are without `RR_K8S_` and in lower case
(`namespace`, `image_pull_policy` and so on). A value there wins over the
variable.

### How the engine reaches a pod

Inside every pod the task listens on port 5570. With `RR_K8S_REACH=auto`, an
engine that is a pod itself dials the task's pod IP, and any other engine
forwards a port of its own `127.0.0.1` to the pod (`kubectl port-forward`) and
dials that. `pod` and `forward` choose one way or the other wherever the engine
runs. The task authenticates the engine with a per-run token either way. The
task listens on IPv4 only, so dialling the pod's IP needs a cluster that gives
pods an IPv4 address.

### Node autoscaling

A task's pod is never replaced, so a node autoscaler that empties a node to
save on machines ends the tasks on it. The engine therefore puts two
annotations on every task's pod, which tell the autoscaler to leave the node
alone while the task runs:

- `karpenter.sh/do-not-disrupt: "true"`:
  [Karpenter](https://karpenter.sh/docs/concepts/disruption/#pod-level-controls)
  leaves the node out of consolidation, and out of drift unless its NodePool
  sets a `terminationGracePeriod`.
- `cluster-autoscaler.kubernetes.io/safe-to-evict: "false"`:
  [Cluster Autoscaler](https://github.com/kubernetes/autoscaler/blob/master/cluster-autoscaler/FAQ.md#what-types-of-pods-can-prevent-ca-from-removing-a-node)
  does not scale the node down.

A task can still lose its node, or its place on it, when:

- the NodePool sets a `terminationGracePeriod`: once a node expires, drifts or
  is deleted by hand, Karpenter waits for its tasks for that long, then deletes
  their pods. Without it, the node takes no new pods and stays until they end;
- a spot node is interrupted, or Karpenter repairs an unhealthy node;
- the node is drained, by `kubectl drain` or an upgrade, or runs short of memory
  or disk, or a pod of a higher priority needs the room.

The other side of it is cost: a task that hangs, or one started with no idle
limit (`ttl: 0`), keeps its node until it is stopped. A `terminationGracePeriod`
on the NodePool bounds that for a node that has to be replaced. From Karpenter
1.12 a duration protects a task for that long after its pod starts, and no
longer:

```bash
RR_K8S_POD_ANNOTATIONS='{"karpenter.sh/do-not-disrupt": "8h"}'
```

An older Karpenter ignores a duration, and every version ignores `"1d"` (the
units are `h`, `m` and `s`): the task is then not protected at all. To let both
autoscalers empty nodes with tasks on them, set the first annotation to
`"false"` and the second to `"true"`.

On GKE Autopilot the second one, at `"false"`, asks for an
[extended run time](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/extended-duration-pods)
of up to 7 days, with limits of its own: no Spot pods, and higher minimum
resource requests.

An engine that runs as a pod needs the same annotations on its own pod
(`engine.podAnnotations` in the Helm chart): its tasks stop with it.

### How it differs from docker

- **Files and storage.** A pod shares no filesystem with the engine, and
  nothing is mounted into it: only the directories named in `RR_K8S_MOUNTS`
  are copied in, when the task starts; as under docker, a variable a child
  process would not get is skipped unless `RR_SUBPROCESS_ENV` lists it. As
  under docker, the run downloads the packaged nodes its pipeline names from
  the engine over its own connection after it starts. The file-system and
  skills tools reach the store through the engine, as under docker.
- **CPU and memory readings.** They come from the cluster's metrics API, about
  every 15 seconds, and lag behind the task by a few seconds. With the
  `pods/exec` permission the engine also reads the task container's own CPU
  total from its cgroup (`kubectl exec` of `cat`), up to the moment the task
  ends, and bills by it. The task's code could alter that total, so it only
  adds to what the metrics API measured: the time no reading of that API covers
  yet, as a rule the last half a minute or less, and no more in it than the
  container's CPU limit. When that API measures nothing of a pod, the total
  alone bills its CPU, up to the same limit: no more than the task could really
  use. Without the permission (the engine's log says so once), without a CPU
  limit (`RR_K8S_CPUS` of `0`), or in an image without `/bin/cat`, the metrics
  API's readings alone bill, and a task's last seconds
  are billed only as far as whole readings reach: one averaged over a window
  that began before the task was ready adds nothing at the end, so a task of
  less than about half a minute may be billed for little or no CPU. Only the
  task's own container is billed for CPU, not one a service mesh adds to the
  pod.
  `pods/exec` lets its holder run any command in any pod of the task
  namespace: grant it only in a namespace that holds nothing but tasks.
  Before its first task the engine lists the pods' metrics once: without
  a metrics server, or without `list` on `pods.metrics.k8s.io`, tasks read
  zero, except for the CPU total above where the engine can read it. A hosted
  engine (`--saas`), which bills a task by its CPU, waits for that list and
  starts no task until it can be read; any other engine starts its tasks
  without waiting and logs a warning when the list fails. The check shows only
  that the list can be read: a metrics server that answers but cannot read the
  nodes the tasks run on passes it, and those tasks read zero too, with the same
  exception. Docker Desktop's cluster has no metrics server, and metrics-server
  there also needs `--kubelet-insecure-tls`, or its API answers 503: a hosted
  engine on it starts no task, any other only warns.
- **Task output.** It reaches the engine and its clients as it does today. The
  node also keeps it as the container's log, so `kubectl logs` shows it while
  the pod exists, as far as the node's log rotation keeps it: the oldest output
  can be gone sooner. There is no setting that turns this off. Reading it takes
  `get` on `pods/log`, which the engine itself does not need.
- **Services on the host.** A loopback address in `--modelserver` is rewritten
  to `RR_K8S_HOST_ALIAS`, as under docker. A cluster has no name of its own for
  the engine's host, so without the alias a task that needs such an address is
  refused before it starts. On Docker
  Desktop's cluster the alias is `host.docker.internal`.
- **Environment.** The values are not in the pod's spec. They travel with the
  task file on the stream the engine attaches to the pod, so reading the Job
  or the pod (`kubectl get`, `kubectl describe`) shows none of them. The
  launch's egress token follows the task file on that stream and goes to the
  engine alone, which keeps it in memory: it is not unpacked into the pod with
  the task file.
- **User.** Tasks run as uid and gid 1000, the node image's user, whatever the
  image's `USER` says, and never as the engine's. The task's command runs
  through the image's entrypoint, as under docker, so an image of your own in
  `RR_K8S_IMAGE` must keep the node image's entrypoint (tini) or have none.
  It must also let uid 1000 run the engine and write under
  `/opt/rocketride` and `/opt/data`.
- **A pod that goes away.** A pod that someone else deletes while its task
  runs is told to stop first: the task reports its cancel and ends as
  `Stopped`. A pod that is gone before it showed an exit code, with no word
  from its task, ends as `Stopped unexpectedly`, and so does one whose
  container the kubelet could not locate (`ContainerStatusUnknown`, with an
  exit code of 137 the kubelet gives it). So does a task whose output has ended
  while its pod shows no exit code; the engine then deletes the pod.
- **Cleanup.** The engine deletes each Job, and its pod with it, when the task
  ends, and at start it removes the Jobs labelled with its `RR_K8S_INSTANCE`
  that an earlier run left behind. A finished Job it never got to is removed
  by the cluster after `RR_K8S_TTL`. A Job the cluster does not delete is named
  in a warning, and the engine keeps trying, about once a minute, until it is
  gone. Every five minutes the engine also deletes task pods in its namespace,
  whichever `RR_K8S_INSTANCE` they carry, that have stayed `Pending` five
  minutes longer than the `RR_K8S_START_TIMEOUT` they were started with: no
  start waits for them any more, and they would hold their place in the
  namespace's quota. An engine that works through the key service deletes only
  those of its own instance.

The other [known limits](#known-limits) above hold here too: no GPU, no files
of the engine host, a
crash dump that stays in the container, an exit code that is the container's
(137 for `SIGKILL`), a pod that is gone before it showed an exit code ending as
`Stopped unexpectedly` (above), and a task that loses its connection to the
engine ending as `Stopped unexpectedly`. The network one is docker's: a pod reaches whatever the
cluster's network allows, so restrict its egress with a NetworkPolicy in the
tasks' namespace if tasks must not reach your internal network or the cloud's
metadata address (`169.254.169.254`). A NetworkPolicy covers the pods of its own
namespace only: where `RR_NODE_BOX_NAMESPACE` names another one for the boxes,
put the policy there too (by default the boxes run in the tasks' namespace). A NetworkPolicy
has an effect only where the cluster's network plugin enforces it: check that
yours does.

## Related

- [Self-hosting](/operate/self-hosting): install and start the engine.
- [Docker](/operate/self-hosting/docker): run the engine itself in a container.
- [Security](/operate/security): what a task can see.
