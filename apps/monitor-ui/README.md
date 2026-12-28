# Server Monitor

Watch the server you are connected to: which tasks are running, which engine
each one is on, what requests are in progress, who is connected, and what
just happened. Tasks, engines and requests are pushed by the server as they
change, so that part of the screen is live without polling. Everything here
is read-only: the monitor shows you the server; it never changes it.

Server Monitor runs in the RocketRide shell and as a panel inside the
RocketRide VS Code extension. It is the same app either way.

## Before you start

- **An authenticated connection.** The app monitors the server your shell is
  connected to; there is no server picker inside it.
- **The `task.monitor` permission.** With it you see the tasks you could
  already see elsewhere: your own, your team's when you have the team view,
  and your organization's when you are its admin. A platform operator
  (`sys.admin`) sees every task. Without the permission the Engines and Tasks
  pages say so and show nothing.

## The words on screen

- **Task**: one caller's run of a pipeline. Each task has its own user.
- **Agent**: the tasks that run the same pipeline, grouped by its address.
- **Engine**: the process a task runs on. A task points to one engine, or to
  none. A **shared** engine runs many tasks of the same pipeline shape, a
  **private** engine belongs to one owner, and a **listener** engine runs a
  source that works on its own.
- **Pipe**: a request a task has open on an engine.
- **IGlobal set**: the context a task's pipes run on inside an engine. It is
  built for one caller of one task from one configuration, and shown inside
  the task and the engine.

A task is in one of these states, drawn the same way on every page (filled,
outlined or dashed, always with its label):

| State | Meaning |
| --- | --- |
| Pipes open | On an engine, with requests in progress. |
| Idle | On an engine, no request in progress. |
| Starting | Its engine is starting. |
| Draining | Restarted; finishing requests on its old engine. |
| Releasing | Its configuration changed; an old IGlobal set is being let go. |
| Awaiting request | Restarted; its next request starts the new engine. |
| Dormant | Its engine stopped; the next request starts it again. |
| Failing | Its requests are not working right now. |

**Failing** means the task's last three requests all failed (one that
completes clears it), or its engine crashed and has not come back.

**Needs attention** is narrower than "not idle". Draining, releasing and
awaiting a request are routine and pass by themselves. A task needs attention
when it is failing, when it has been draining for more than 5 minutes, or
when it has been releasing an old IGlobal set for more than 15 minutes.

The **verdict** on the Overview is one of three:

| Verdict | When |
| --- | --- |
| Problem | A task's engine crashed and has not come back, or at least 10% of the active tasks are failing (and at least 3). |
| Attention | Any task needs attention. |
| Healthy | Neither. |

## The five pages

The sidebar menu switches between five pages. The entries carry live counts.

### Overview

Server health at a glance:

- **The pulse strip**: the verdict with its reason, and five live numbers
  with a short history each: pipes open, completions per minute, CPU, memory
  and connections.
- **Where the load is**: every task traced from its agent, to its engine, to
  its state. The width of a band is the number of tasks.
  Every agent is listed by name with its number of tasks, most tasks first;
  the chart is as tall as the list needs and scrolls with the page.
- **Every engine**: one mark per engine, sized by the tasks on it.
- **Tasks by org**: one bar per organization, with the share that has pipes
  open.
- **Needs attention**: the tasks that need it, grouped by reason.
- **Last hour**: activity per minute, and the latest events.

Anything that names a task, an engine or an agent can be clicked.

### Engines

One tile per engine, most tasks first. A tile shows the engine's kind, what
it runs, its CPU and memory, how many tasks and open pipes it has, and one
small cell per task on it. Past 180 cells a tile says how many more there
are. A tray under the tiles holds the tasks that are on no engine.

Above the tiles: a text filter (agent, caller, organization or rung), a
state selector, an engine-kind selector, a sort selector and a "Needs
attention only" toggle. A filter dims the cells that do not match and hides
the tiles with no match.

Click a tile's heading for the engine, or a cell for one task.

### Connections

Every client attached to the server, as a full grid: client name and
version, connection id, messages in and out, and connection time. Paging,
sorting, filtering and search run server-side, and the current page
re-requests every three seconds. Clicking a row opens the connection's
record panel, which lists the tasks the connection is attached to; a task
that can be matched opens in the detail pane.

### Tasks

One row per task. The default view groups the rows by agent, so many callers
of one agent are one line that expands; "All tasks" is the flat grid. Columns
include the caller, the rung, the engine, elapsed time, completions, idle
time against the TTL, and the state.

CPU and memory are shown for a task on a private or listener engine only. On
a shared engine those figures are the engine's, never one task's, so the cell
links to the engine instead.

### Activity

The live event stream as a sortable grid: connects and disconnects, task
lifecycle events, engines starting and ending, IGlobal sets being built,
released and ended, and security and system events. A type filter narrows
the stream.

## The detail pane

A click on a task, an engine or an IGlobal set opens it in the pane on the
right. The three views link to each other:

- **Task**: a small drawing of the task, its engine and its open pipes
  (dashed when it is leaving an old engine), then its pipes, IGlobal sets,
  engine, caller context, environment layers, task details and progress.
- **Engine**: what it runs, its process, how it is shared, its open pipes,
  and the tasks on it grouped by agent. A group with many callers has its
  own filter.
- **IGlobal set**: its nodes, when it was built, what keys it, and the task
  and engine it belongs to. "Open context" shows the same set as a full page.

The pane stays open while you click other cells and tiles. If the thing it
shows ends, the pane says so and stays until you close it.

## How the data flows

- **Tasks, engines, pipes and IGlobal sets are pushed.** The app subscribes
  once. The server answers with the whole picture and then sends only what
  changed, at most once a second. The Overview, Engines and Tasks pages make
  no repeating request.
- **Connections and the server's uptime are polled** every three seconds, as
  before.
- **Activity events are pushed** live over the same connection.

After a reconnect the app subscribes again and the picture is replaced. If
an update is ever lost, the app notices the gap and asks for a fresh picture.

## Limits

- **Read-only.** The monitor cannot stop a task or an engine, disconnect a
  client, or change anything on the server.
- **A shared engine's process figures are for operators.** CPU, memory, pid
  and the total number of tasks on a shared engine describe other people's
  work too, so only `sys.admin` is sent them. Everyone else sees the engine,
  its kind and their own tasks on it. On a standalone server (the one you run
  yourself, with one user) every task is yours, so you see these figures too.
- **Names come from open connections.** The server keeps no directory of
  users. A user or organization with no connection open is shown by id.
- **History is collected in the app.** The Overview's short histories and
  the Activity stream start empty when the app opens and are gone on reload.
  Activity holds two lists of 200: the 200 most recent task and dashboard
  events together, and the 200 most recent engine and IGlobal changes
  together. A burst of one kind can push the other kind out of its list.
- **Meters are orientation, not capacity.** The memory meter fills against a
  fixed 2 GB reference: read the number, not the fill level.
- **Pipes of two sets cannot always be told apart.** While a task holds an
  old IGlobal set beside a new one on the same engine for the same caller,
  both sets list that caller's open pipes.
