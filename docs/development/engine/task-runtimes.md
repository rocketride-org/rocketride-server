---
description: "How the engine server runs each pipeline task as a child process, a container or a Kubernetes Job, and how to test all three."
---

# Testing the task runtimes

The engine server (`ai/eaas.py`) runs every pipeline as a **task**, and
`--runtime` decides what a task is: a child process, a container or a
Kubernetes Job. This page is about testing all three end to end, and seeing
what happens while you do. What each runtime does and every `RR_DOCKER_*` and
`RR_K8S_*` setting is on the public page
[Tasks in Containers](../../public/product/operate/self-hosting/task-containers.md);
none of that is repeated here.

Commands are given as `./builder`; on Windows type `.\builder`. Where the two
shells differ, both are shown.

## The three runtimes

| `--runtime` | A task is                                        | What it needs                                                                      |
| ----------- | ------------------------------------------------ | ---------------------------------------------------------------------------------- |
| `spawn`     | a child process of the engine                    | nothing beyond a build                                                             |
| `docker`    | a container from `rocketride/node:<version>`     | a docker daemon, and that image on it                                              |
| `k8s`       | a Kubernetes Job of one pod, from the same image | `kubectl`, a cluster on your machine, a namespace, and the image where pods get it |

Without the flag an engine runs `spawn`, `--saas` or not.

## Preparing

`spawn` needs only `./builder build`. To see that the engine starts, from
`dist/server`: `./engine -c "print('engine loads')"`.

### docker

The node image is built from a Linux `dist/server`, so where you build it
depends on your OS ([Image tasks](../../../docker/README.md#image-tasks) has
the details):

| You are on | Run                                                                                                                         |
| ---------- | --------------------------------------------------------------------------------------------------------------------------- |
| Linux      | `./builder container:build`                                                                                                 |
| Windows    | `.\builder container:build-on-wsl --checkout=<the checkout in WSL>`, then `.\builder container:sync-from-wsl`               |
| macOS      | pull the published node image of the engine's version and tag it `rocketride/node:<version>` (there is no local build task) |

```bash
docker images rocketride/node                 # expect <version> and <version>-clean
docker info --format '{{.OperatingSystem}}'   # which daemon: Docker Desktop, or a Linux engine
docker system df                              # the image takes several gigabytes
```

The first build is long: it fills the image's wheel cache. A rebuild with
nothing changed takes seconds.

A custom node runs in a light image of its own, `rocketride/nodebox:<version>`. It holds no engine, so every OS with a
daemon builds it: `./builder container:build-box`.

A task runs the Python that is **in the image**, not the one in your checkout.
After editing Python, refresh the image, which takes seconds:

```bash
./builder container:sync
```

The check `container:test` makes on the image is a shell script, and it runs
alone against a daemon that has the image (on Windows, run it in the WSL
distribution). It takes the seeded nodes the image's cache was warmed from, the
build's `dist/server/seed/nodes`:

```bash
sh docker/test-node-image.sh rocketride/node:<version> dist/server/seed/nodes   # the engine as a task gets it; installs from the cache alone
```

#### On Windows: the image comes from WSL

`dist\server` on Windows holds a Windows engine, so the image's binaries are
built in a second checkout, inside a WSL distribution, and reach Docker Desktop
from there. Three tasks, run in the Windows checkout, in this order:

| Step | Run                                                         | Needed after                                                       |
| ---- | ----------------------------------------------------------- | ------------------------------------------------------------------ |
| 1    | `.\builder container:build-on-wsl --checkout=<path in WSL>` | a change to C++, or to anything else that step 3 does not carry    |
| 2    | `.\builder container:sync-from-wsl`                         | every step 1, when the distribution has a docker daemon of its own |
| 3    | `.\builder container:sync`                                  | a change to Python; after such a change this step alone is enough  |

Step 1 builds whatever the WSL checkout has checked out. It touches neither
tree, prints the commit of each, and warns when they differ. So bring that
checkout to your commit first; no push is needed, it can fetch from the
Windows checkout:

```bash
# in the WSL checkout; a fetch carries commits, not uncommitted changes
git fetch /mnt/<drive>/<path to the Windows checkout> <branch>
git switch --detach FETCH_HEAD
```

`RR_WSL_CHECKOUT` stands in for `--checkout=`, and `--distro=` or
`RR_WSL_DISTRO` names a distribution other than `Ubuntu-22.04`. Steps 1 and 2
check the WSL side first and name the first missing piece. With Docker
Desktop's WSL integration turned on for the distribution, both sides share one
daemon and step 2 reports that there is nothing to copy.
Step 1 runs the WSL checkout's builder in a login shell, so `node` must be on
that shell's `PATH`, or nvm must be installed in `~/.nvm`. Steps 1 and 2 check
the WSL daemon without a login shell: pick it with a docker context, not with
`DOCKER_HOST` set only in `~/.profile`.
[Image tasks](../../../docker/README.md#image-tasks) has the rest.

Step 3 copies the Python trees of `dist\server` — `ai/`, `nodes/`,
`rocketride/` and `rocketride_common/` — over the image. The engine,
`libengine.so`, the C++ nodes and the other libraries come only from step 1.

**Nothing on Windows notices stale binaries.** On Linux `container:sync`
compares `dist/server/libengine.so` with the image's `rocketride.engine-sha256`
label and warns when they differ. On Windows there is no Linux engine to
compare with, so it only notes that the image keeps the engine it was built
with: an image can carry today's Python on an engine built days ago. To see
it, read the label on both sides:

```powershell
docker inspect --format '{{json .Config.Labels}}' rocketride/node:<version>-clean
wsl -d Ubuntu-22.04 -- docker inspect --format '{{json .Config.Labels}}' rocketride/node:<version>-clean
```

The two `rocketride.engine-sha256` values must be the same, and equal to the
engine the WSL checkout holds now
(`wsl -d Ubuntu-22.04 -- sha256sum <checkout>/dist/server/libengine.so`). With
one shared daemon both commands read the same image, and only that last
comparison says anything.

For `--runtime=k8s` the same image serves: Docker Desktop's cluster uses the
daemon's images. A kind cluster keeps a copy of its own, so
`kind load docker-image rocketride/node:<version> --name <name>` again after
every build or refresh (`<name>` is the cluster's: `dev` for the context
`kind-dev`).

### k8s

`kubectl` asks the cluster of your current context and kubeconfig: when the
engine runs with `RR_K8S_CONTEXT`, or with a `KUBECONFIG` its `.env` sets,
give each `kubectl` command on this page the same, `--context <context>` and
that `KUBECONFIG`.

1. **A cluster on your machine.** Docker Desktop has one (Settings →
   Kubernetes → Enable Kubernetes; its context is `docker-desktop`). kind works
   too (its contexts are `kind-<name>`).

   ```bash
   kubectl config current-context    # docker-desktop
   kubectl get nodes                 # one node, STATUS Ready
   ```

2. **The namespace.** The engine never creates it.

   ```bash
   kubectl --context <context> create namespace rocketride-tasks
   # optional: a task's pod fits the restricted Pod Security Standard
   kubectl --context <context> label namespace rocketride-tasks pod-security.kubernetes.io/enforce=restricted
   ```

3. **The image, where the cluster's nodes get it.** Docker Desktop's cluster
   uses the daemon's own images, so the docker preparation above is all it
   takes. Any other cluster has to be given the image: with kind,
   `kind load docker-image rocketride/node:<version> --name <name>`. To see
   what a node has:

   ```bash
   # Linux / macOS
   kubectl get nodes -o jsonpath="{range .items[*].status.images[*]}{.names[*]}{'\n'}{end}" | grep rocketride/node
   ```

   ```powershell
   # Windows
   kubectl get nodes -o jsonpath="{range .items[*].status.images[*]}{.names[*]}{'\n'}{end}" | Select-String rocketride/node
   ```

**The context rule.** `nodes:test --runtime=k8s` runs only against a cluster
on your machine. It accepts the contexts `docker-desktop`, `kind-*`, `k3d-*`,
`minikube`, `rancher-desktop` and `orbstack`, and refuses any other before it
asks the cluster anything. A local name is not enough: the context's cluster,
read from the kubeconfig, must be on this machine too, so a `kind-dev` that
points at a remote cluster is refused as well. Its API server must be
`localhost`, `0.0.0.0`, `[::1]`, a `127.x.y.z` address in its usual spelling
(not `127.1`, `0177.0.0.1` or `2130706433`), or Docker's
`kubernetes.docker.internal` or `host.docker.internal`; for `minikube` also an
address of a private network (`10.x`, `172.16.x` to `172.31.x`, `192.168.x`).
The cluster must set neither `proxy-url` nor `tls-server-name`: a proxy takes
even a loopback address to another machine, and a TLS server name is the usual
sign of a tunnel. A proxy in kubectl's environment (yours, or the engine's
`.env`) is refused too: `HTTPS_PROXY` or `https_proxy` for an `https://` server,
`HTTP_PROXY` or `http_proxy` for an `http://` one. kubectl goes around it only
to `localhost` (in lower case), to a loopback address, and to a host that
`NO_PROXY` (or `no_proxy`) names. So with a proxy set, any other server is
accepted only when `NO_PROXY` holds `*`, the host itself, or, for a host name, a
domain it ends in (`docker.internal`, `.docker.internal` or `*.docker.internal`);
an address such as `192.168.49.2` must be listed whole. An entry
the check does not read, such as a CIDR or a host with a port, does not count:
add the host itself. A tunnel the kubeconfig does not name, such as `ssh -L` or
`kubectl port-forward` to a remote API server, cannot be seen in it and is not
detected. The context is `RR_K8S_CONTEXT` when set (in the environment or in
the engine's `.env`), else `kubectl`'s current one, and the tests run on the
one the check judged, in the namespace it checked. With `--taskserver` none of
this applies: the builder starts no server and checks no context, the tests
run on the server you named and on whatever cluster it uses, and `--runtime`
only tells the tests which runtime that server runs.

## Unit tests

```bash
./builder ai:test
```

This lane needs neither a daemon nor a cluster. The launcher tests drive each
runtime against a fake CLI that records every command:

| File under `packages/ai/tests/ai/`         | Covers                                      |
| ------------------------------------------ | ------------------------------------------- |
| `modules/task/test_launcher_subprocess.py` | `spawn`, and how a runtime is chosen        |
| `modules/task/test_launcher_docker.py`     | `docker`                                    |
| `modules/task/test_launcher_k8s.py`        | `k8s`                                       |
| `test_eaas_runtime.py`                     | `--runtime` and its default on `ai/eaas.py` |

To run one file, or a few, pass pytest's own options through `ai:run-pytest`,
one token per `--pytest=` flag:

```bash
./builder ai:run-pytest --pytest=-k --pytest=test_launcher_k8s
./builder ai:run-pytest --pytest=-k "--pytest=test_launcher_docker or test_eaas_runtime"
```

These tests import `ai` from the source tree, so `ai:run-pytest` tests an edit
as it is, with no build in between.

The builder's own checks for the container and cluster tasks run without the
engine, and so does the lint CI runs on the build scripts:

```bash
node --test scripts/lib/registry.test.js nodes/scripts/container-checks.test.js
pnpm run lint:scripts
```

For the Python, `ruff check` and `ruff format --check`, as in
[CI Gates](../ci-gates.md).

## Node tests

```bash
./builder nodes:test                     # spawn
./builder nodes:test --runtime=docker    # every task in a container
./builder nodes:test --runtime=k8s       # every task in a Job
./builder container:test                 # Linux only: container:build, the image probes, then the tests that start a task, under docker
```

`container:test` runs only the node tests that reach the test server, the ones
that can start a task (pytest's `--tasks-only`, which `nodes/test/conftest.py`
adds): a test that starts no task gives the same result wherever tasks run, and
`nodes:test` has run it. It leaves out the static checks `nodes:test` ends with
for the same reason. The whole suite under a runtime is
`./builder nodes:test --runtime=docker`. A test reaches the server through the
`client` fixture of `nodes/test/conftest.py` or anything built on it, a `rig`
fixture, the live Discord tests' `engine` fixture, or, when it connects by
itself, the `requires_server` marker; mark a new test that way or
`container:test` will not run it.

For the two `nodes:test` lines, expect the same counts as under spawn, except
two kinds. The case of each node with the `filesystem` capability
(`local_text_output`) skips: such a task refuses it before it starts. And the door
tests (those with a `rig` fixture) are deselected, so they are in neither the
passed nor the skipped count: they build their pipeline from the
`test_doors` node, and a test node is left out of the node image. A node's doors
themselves (`self.state`, `self.files`, `self.database`, `self.vector` and
`self.graph`) go over the task's connection to the engine under every runtime. Unless
`--taskserver` names one, the builder starts a test server of its own and prints
`Server ready on port <port> (mocks enabled, runtime <name>)`.

Under `docker` and `k8s` the builder does three more things:

- **Checks first.** `nodes:docker-preflight` wants a daemon and the image;
  `nodes:k8s-preflight` wants `kubectl`, a local context, the namespace and,
  on Docker Desktop, the image on Docker Desktop's own daemon: a docker CLI
  whose context reaches a daemon that does not say it is Docker Desktop is
  refused. That checks what the daemon says it runs, not which machine it
  is on: another machine's Docker Desktop passes, and its image is not the
  one the local cluster runs, so keep the CLI's context on this machine's
  Docker Desktop (`docker context ls`). The check ignores `DOCKER_HOST` and
  `DOCKER_CONTEXT`, from the shell or the project `.env`: an image built
  while one of them names another daemon is not the one checked, so build
  with them unset. Each stops at the first missing piece and says how to
  add it. `container:test` also stops when the
  engine would run the tasks in another image or on another daemon than the
  ones it built with:
  a `RR_DOCKER_IMAGE` of another image, or a `DOCKER_HOST` or
  `DOCKER_CONTEXT` that only `dist/server/.env` sets. It refuses
  `--taskserver` too: it tests on a server it starts itself.
- **Tells the test server what it needs.** The test mocks reach every task
  (`RR_DOCKER_MOUNTS`, `RR_K8S_MOUNTS`). Under `k8s` its Jobs are labelled with
  an id of that server's own (`nodes-test-<uuid>`), and it also sets
  `RR_K8S_IMAGE_PULL_POLICY=Never`, names the context it checked, and on Docker
  Desktop sets `RR_K8S_HOST_ALIAS=host.docker.internal`. A `RR_K8S_*` value
  you set yourself wins, except `RR_K8S_INSTANCE`: under an id of another
  engine the test server would delete that engine's Jobs.
- **Cleans up after the server stops.** A task container removes itself when
  its task ends. Under `k8s` the last line reads
  `Server stopped, N task job(s) removed` and `N kubectl process(es) ended`.

The tests that use the store, such as `tool_filesystem/test_live_anchor.py`
and `media_inspect/test_live.py` (its pipeline saves through it), run as under
spawn: a task reaches the store through the engine, whatever the runtime.

To run a few tests rather than all of them:

```bash
./builder nodes:test --runtime=docker --pytest-pattern=live_anchor
./builder nodes:test --runtime=k8s --pytest-pattern=live_anchor --pytest-parallel=off
```

Writing node tests is covered in [Node Testing](../nodes/testing.md).

## Running the engine server by hand

The server runs the copy of the Python tree in `dist/server`, not your
sources. The test tasks bring that copy up to date themselves; before a start
by hand, after an edit, do it yourself:

```bash
./builder ai:sync nodes:sync
```

Then start it through the builder, which builds first and listens on port
5565:

```bash
./builder server:run --runtime=docker
./builder server:run --runtime=k8s --trace=debugOut
```

Or the engine binary itself, from inside `dist/server`:

```bash
# Linux / macOS
cd dist/server
./engine ./ai/eaas.py --host=127.0.0.1 --runtime=docker
```

```powershell
# Windows
cd dist\server
.\engine.exe ./ai/eaas.py --host=127.0.0.1 --runtime=docker
```

Under `docker` and `k8s` the startup banner is followed by
`Task runtime: docker` (or `k8s`); under `spawn` there is no such line. Add
`--port=` to listen elsewhere.

`--runtime=k8s` reads its settings from the environment. The locally built
`rocketride/node:<version>` is never pulled; an image of another name in
`RR_K8S_IMAGE` is pulled when the node lacks it, unless
`RR_K8S_IMAGE_PULL_POLICY=Never`:

```bash
# Linux / macOS
./engine ./ai/eaas.py --host=127.0.0.1 --runtime=k8s
```

```powershell
# Windows
.\engine.exe ./ai/eaas.py --host=127.0.0.1 --runtime=k8s
```

Set `RR_K8S_CONTEXT` to pin the cluster. If the engine is started with a model
server or a database at a loopback address of this host (`localhost`,
`127.0.0.1`), also set `RR_K8S_HOST_ALIAS` (on Docker Desktop,
`host.docker.internal`); without it such a task is refused.

### Give it something to run

The Python client's CLI is part of `dist/server`, so the engine's own Python
runs it. Save this pipeline, which needs no keys, as `hello.pipe`:

```json
{
	"schema": 2,
	"project_id": "11111111-2222-3333-4444-555555555555",
	"version": 1,
	"components": [
		{ "id": "webhook_1", "provider": "rocketride.webhook", "config": { "mode": "Source", "type": "rocketride.webhook" } },
		{ "id": "parse_1", "provider": "rocketride.parse", "config": {}, "input": [{ "lane": "tags", "from": "webhook_1" }] },
		{
			"id": "response_text_1",
			"provider": "rocketride.response_text",
			"config": { "laneName": "text" },
			"input": [{ "lane": "text", "from": "parse_1" }]
		}
	]
}
```

In a second terminal, in `dist/server`, point the CLI at the server. The
engine binary keeps `--pipeline` for itself, so the pipeline file goes in a
variable. `MYAPIKEY` is the engine's built-in development key.

```bash
# Linux / macOS
export ROCKETRIDE_URI=http://127.0.0.1:5565 ROCKETRIDE_APIKEY=MYAPIKEY
export ROCKETRIDE_PIPELINE=/path/to/hello.pipe
rrcli() { ./engine -c "from rocketride.cli.main import main; main()" "$@"; }
```

```powershell
# Windows
$env:ROCKETRIDE_URI = 'http://127.0.0.1:5565'; $env:ROCKETRIDE_APIKEY = 'MYAPIKEY'
$env:ROCKETRIDE_PIPELINE = 'C:\path\to\hello.pipe'
function rrcli { .\engine.exe -c "from rocketride.cli.main import main; main()" @args }
```

```bash
rrcli start                                       # Pipeline started.  Token: =control/...
rrcli list                                        # Status: Webhook ready - system is ready to accept requests
rrcli upload ../../README.md --token =control/... # Uploaded 1 of 1 file(s)
rrcli stop --token =control/...                   # Task =control/... terminated.
```

`--token` takes the token `start` printed. Between `start` and `stop` the
task is running: that is the time to look at
it.

## Watching a task

**Any runtime.** The server prints to its terminal. `--trace=debugOut` adds
the launcher's own lines, which start with `[docker]` or `[k8s]`: what the
daemon or cluster is, how a task is dialled, what was removed at startup. With
`--dumps`, a crashed task's minidump lands in `dist/data/logs/` under spawn;
under docker or k8s it is written inside the container or the pod and is
removed with it. Its name carries the task's token and ends in `.dmp`, or
`.mdmp` from a Windows engine. [Crash Reporting](crash-reporting.md) explains
how to read one.

**spawn.** The task is a process whose parent is the server. Its command line
names a task file in the temp directory, created for you alone, and
`--data_host=127.0.0.1`: the task listens on loopback only.

```bash
# Linux / macOS
ps -ef | grep '[a]i/node.py'
```

```powershell
# Windows
Get-CimInstance Win32_Process -Filter "Name='engine.exe'" |
  Where-Object CommandLine -like '*node.py*' | Select-Object ProcessId, ParentProcessId, CommandLine
```

**docker.** Every task container is named `rr-<task id>-<12 hex>`, a name
chosen before `docker create` runs, so a create timed out on its way is
removed by that name: the rollback looks for it for another 60 s, as the
daemon may make it after its CLI is killed. One made later still is never
started, and goes with the sweep of abandoned starts
([below](#cleaning-up-and-common-problems)). A start stopped during the
create waits for the create's answer, then removes the container. It carries
two labels: `rocketride.task` (the task id) and `rocketride.eas` (the engine
instance).

```bash
docker ps --filter label=rocketride.task
docker top <container>            # tini, then ./engine ai/node.py /opt/data/task.json ...
docker stats --no-stream <container>
docker inspect <container> --format '{{.Config.User}} {{.HostConfig.CapDrop}} {{json .NetworkSettings.Ports}} {{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'
```

`docker inspect` shows the user the task runs as — the engine's own uid and
gid, or `rocketride`, the image's user, when the engine runs on Windows — and
`[ALL]` capabilities dropped. On Docker Desktop `docker ps` shows the data
port published on `127.0.0.1`, and the host's own process list shows nothing
of the task: the container lives in Docker Desktop's VM. On a local Linux
Docker Engine there is no published port, the engine dials the container's
IP, and `ps` on the host shows the task too. Both ways of reaching a task
deserve a run; a Linux engine inside a WSL distribution gives the second.
`docker logs` is empty unless the server was started with
`RR_DOCKER_LOG_DRIVER=json-file`.

**k8s.** A task is a Job named `rr-<task id>-<12 hex>` and its one pod. Both
carry the same two labels, cut to what a label allows; a value that had to
change, or that already ends in `-` and 8 hex, ends in 8 hex of a hash of the
whole value, so two instances do not share one: select by the value the
`rocketride.eas` column shows, not by the instance id. The Job's
annotations `rocketride.task-id` and `rocketride.eas-instance` hold the values
as they were. A start stopped during `kubectl create` waits for the create's
answer, then deletes the Job: the API server makes it even when its kubectl
is killed. A create timed out on its way is looked for the same way, for
another 60 s, and its Job deleted; the API server gives up a request after
60 s by default. When the API server makes the Job after that, its pod ends by
itself once it runs, as nobody sends it a task, and one that stays `Pending`
goes with the sweep of abandoned starts
([below](#cleaning-up-and-common-problems)). A create refused because a Job of
that name exists deletes nothing: that Job is another run's. The pod's
annotation `rocketride.start-timeout` holds the `RR_K8S_START_TIMEOUT` of the
engine that made it, for that sweep.

```bash
kubectl -n rocketride-tasks get jobs,pods -l rocketride.task -L rocketride.task,rocketride.eas
kubectl -n rocketride-tasks get jobs -l rocketride.task -o jsonpath="{.items[*].metadata.annotations}"
kubectl -n rocketride-tasks logs <pod>
kubectl -n rocketride-tasks describe pod <pod>     # image, limits, events
```

The pod's spec holds no environment values. The server itself keeps
`kubectl` processes: one `get pods --watch` for all its tasks, and per task an
`attach` that carries its input and output. With `RR_K8S_REACH` at its
default, `auto`, a server outside the cluster adds a `port-forward` per task;
`forward` adds one wherever the server runs, and `pod` never does. Each CPU
reading, and the last one before a task's end, also starts a short-lived
`exec` of `cat` in the task's container:

```bash
# Linux / macOS
pgrep -af kubectl
```

```powershell
# Windows
Get-CimInstance Win32_Process -Filter "Name='kubectl.exe'" | Select-Object ProcessId, CommandLine
```

## The key service

A hosted engine (`--saas`) that runs some tasks as child processes and others
as Jobs needs the key service: it refuses the `k8s` runtime without one. An
engine that runs every task as a Job needs none.

The key service runs `kubectl` for the engine. It is a second container of the
engine's own pod, from the same image, and the only one that mounts the
cluster credentials:

```bash
./engine -m ai.modules.task.launcher.key_service
```

Give both containers the same `RR_K8S_KEY_URL`, `RR_K8S_KEY_TOKEN` and other
`RR_K8S_*` settings, and `RR_K8S_INSTANCE` if the engine's port is not 5565.
Set `stdin: true` on both containers: the engine process needs its stdin open.
The service listens on `127.0.0.1` only. It runs the commands the engine needs
for its own Jobs and pods, and creates a Job only with the image, user, limits
and node those settings and the `RR_NODE_BOX_*` ones name, so give both
containers those too. It does not forward ports, so the engine must
reach pods by IP. It takes 64 connections at once. Each box, build and
Job keeps one, and reading a box's CPU takes one more for a moment: keep twice
`RR_NODE_BOX_MAX` plus `RR_CUSTOM_NODE_MAX` under 60. If it stops, the tasks that run as Jobs end, and starts fail
until it is back.

The two variables are `RR_K8S_KEY_URL`, `ws://127.0.0.1:<port>`, and
`RR_K8S_KEY_TOKEN`, a password of at least 32 characters. Give each engine pod
an instance of its own (`RR_K8S_INSTANCE` unset takes the pod's name and the engine's port): an engine
that starts deletes the Jobs of its instance, also those of a pod that still
serves during a rollout.

## Cleaning up and common problems

The engine removes a task's container or Job when the task ends, and at
startup it removes what an earlier run of the **same instance** left
(`RR_DOCKER_INSTANCE`, `RR_K8S_INSTANCE`). While it runs, its cleanup loop
(once a minute) does two things more, in the background:

- **A removal that failed is tried again**, about once a minute, until the
  container or Job is gone: the daemon or the cluster refused it, or it did not
  end in time. That holds for a task's end, a start that failed and the sweep at
  startup. A warning names the object and the reason once (`... was not removed
  (<reason>); it may still run, ...`). A published docker port stays taken
  meanwhile, since the container may hold it, and goes back to the pool with the
  container. The list is in memory: what an engine still holds when it ends is
  left to the next start of the same instance. It holds 1000 at most, and past
  that only containers that keep a port: the warning then says that the engine
  does not try again, and what it names is left to that next start, or to you.
- **Abandoned starts are swept** every five minutes, whichever instance made
  them. Under docker, a task container that does not run and is more than ten
  minutes old: no start takes that long to run it. Under k8s, a task pod still
  `Pending` five minutes past the start timeout its engine wrote on it
  (`rocketride.start-timeout`), counted from when the sweeping engine first saw
  it; with the key service, only a pod of the engine's own instance. The pod is deleted by its own name, never the Job its labels name, since
  whoever may create pods can write any label; the Job then fails and goes
  after its TTL. A pod without the annotation is left alone, and so is a Job
  that has no pod, as when admission refuses it. A sweep that fails is a
  warning, once until one works again.

A server that is killed removes nothing, and a test run killed before its
teardown leaves its tasks behind. To look, and to clear by hand:

```bash
docker ps -a --filter label=rocketride.task
docker rm -f <container>

kubectl -n rocketride-tasks get jobs,pods -l rocketride.task -L rocketride.eas
kubectl -n rocketride-tasks delete jobs -l rocketride.eas=<value>    # one engine's tasks: its value in the column above
kubectl -n rocketride-tasks delete jobs -l rocketride.task           # every engine's tasks in that namespace
```

A finished Job nobody removed is deleted by the cluster after `RR_K8S_TTL`
seconds. Of the `kubectl` processes a killed server leaves, the API server ends
the watch after its own watch timeout (30 to 60 minutes by default); end it,
and a leftover `port-forward`, yourself. Under
spawn a killed server leaves the files of the tasks it was running
(`task-*.json` in the temp directory); they hold a pipeline's resolved
settings, secrets included, so delete them.

| What you see                                                                              | Why, and what to do                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ----------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A task runs Python you have since changed                                                 | The image is stale: `./builder container:sync`. Under k8s on any cluster but Docker Desktop's, give the image to the cluster again; with kind, `kind load docker-image rocketride/node:<version> --name <name>` (see [Preparing](#k8s)).                                                                                                                                                                                                    |
| `... is not on this daemon`, or `Image ... not found; run ./builder container:build`      | The node image of this version is missing: see [Preparing](#docker).                                                                                                                                                                                                                                                                                                                                                                        |
| `Image ... not found on the node`                                                         | Under k8s, the cluster's node does not have the image: see [Preparing](#k8s).                                                                                                                                                                                                                                                                                                                                                               |
| `the kubectl context <name> is not a cluster on this machine`, or `points at <server>`    | The context rule: `kubectl config use-context docker-desktop`, or set `RR_K8S_CONTEXT` to a local one.                                                                                                                                                                                                                                                                                                                                      |
| `the kubectl context <name> sets proxy-url in its cluster`, or `tls-server-name`          | The context rule: through a proxy or a tunnel the cluster can be on another machine. Remove the field with the command the message gives (`kubectl config unset clusters.<cluster>.<field>`), or use another local context.                                                                                                                                                                                                                 |
| `the kubectl context <name> reaches <host> through the proxy in <variable>`               | The context rule: kubectl takes that proxy from its environment, and the cluster behind it can be on another machine. Add the host itself to `NO_PROXY` (a CIDR does not count), or unset the variable: in your environment or in `dist/server/.env`.                                                                                                                                                                                       |
| `the namespace rocketride-tasks does not exist in <context>`                              | `kubectl --context <context> create namespace rocketride-tasks`.                                                                                                                                                                                                                                                                                                                                                                            |
| `... names this host by a loopback address ...`                                           | Under k8s, a model server or database at a loopback address needs `RR_K8S_HOST_ALIAS`.                                                                                                                                                                                                                                                                                                                                                      |
| A docker or k8s task fails: `... needs to be downloaded from a registry`                  | `RR_DOCKER_UV_OFFLINE` or `RR_K8S_UV_OFFLINE` is `true`, so the task installs from the image's wheel cache alone (`UV_OFFLINE=1`), and the cache lacks the package, such as torch for a model node, or torch's CUDA packages for a node that needs another version of one of the engine's packages. Start the server with `--modelserver`, or set the variable back to `false`, its default (or `uv_offline` under the `docker` or `k8s` key of the engine's `config`, which wins over the variable), so that the task consults the package index (see [Node packages](../../public/product/operate/self-hosting/task-containers.md#node-packages)). |
| On Windows, a test run fails while installing, with access denied on a `.pyd` or a `.dll` | A running `engine.exe` holds the file. `Get-Process engine`, stop the one you started, and run again. If it still happens with no engine running, add `--pytest-parallel=off`.                                                                                                                                                                                                                                                              |
| `git status` shows files you did not edit after a builder run                             | The builder regenerates some tracked files: `packages/client-typescript/src/client/constants.ts`, `packages/ai/src/ai/modules/mcp/credentials.json`, sometimes `pnpm-lock.yaml`. Check with `git diff <file>` that the change is the builder's alone, then `git checkout -- <file>`: it discards every unstaged change to that file, yours included.                                                                                        |

## Related

- [Tasks in Containers](../../public/product/operate/self-hosting/task-containers.md):
  the runtimes and their settings, for operators.
- [Image tasks](../../../docker/README.md#image-tasks): building and
  refreshing the node image.
- [Node Testing](../nodes/testing.md): writing node tests.
- [CI Gates](../ci-gates.md): what CI runs.
