# Graph Explorer

Run read-only Cypher against your graph databases (Neo4j, FalkorDB and
Apache AGE) right inside RocketRide, and read the rows that come back as a
table or on a graph canvas.

Every query travels through a RocketRide graph node in one of your
pipelines, so it reaches exactly the graph that node is configured for, with
that node's permissions. If apps are new to you, read
[Apps](../../docs/public/product/concepts/apps.md) first.

Graph Explorer runs in the RocketRide shell and as a panel inside the
RocketRide VS Code extension, with the same connection list in both.

## Before you start

- **A running graph node.** The nodes that run Cypher are
  [`graph_neo4j`](../../nodes/src/nodes/graph_neo4j/README.md),
  [`graph_falkordb`](../../nodes/src/nodes/graph_falkordb/README.md) and
  [`rocketride_graph`](../../nodes/src/nodes/rocketride_graph/README.md)
  (AGE), in a pipeline you can reach.
- Queries go through the node's `read_query` tool, which is read-only
  whatever the node's other settings say: writes, admin commands and
  procedures the node does not list are refused with the node's own sentence.
  Only the [write console](#write-console) sends `execute`.

## Connections

The sidebar carries your connection list. **New Connection** opens a page
with a name field and a pipe picker that lists only the `graph` nodes of your
pipes; choose a node with **Use**, then **Save**. Hovering a row offers edit
and delete (delete asks once more inline); clicking it opens the connection.

A connection is the node's pipe address and component id, nothing else: it
holds no secret. The list is saved per user on the server you are connected
to, in `.workspace/rocketride.graph.json`, so it is there after a reload and
in every host. A pipe published again under a new address leaves its saved
connections pointing at the old one; add the node again.

There are no direct connections: the app never starts a pipeline of its own.

## The Explore button

A running Neo4j, FalkorDB or AGE node shows an **Explore** button on the
canvas. It opens that node in Graph Explorer, bound to the running pipeline's
address, with no saved connection behind it.

## Running a query

Opening a connection first asks the node for its `dialect`:

- A Neo4j, FalkorDB or AGE node gets a Cypher editor. **Run** (or
  Ctrl/Cmd+Enter) sends the text to `read_query` on the client of the
  document you are in, and the rows show in the results grid under
  **Table**, with a count of rows, nodes and relationships beside **Run**;
  **Graph** draws the same result (see [The graph canvas](#the-graph-canvas)).
  The grid's gear menu exports the rows (see
  [Overview and export](#overview-and-export)) and chooses columns, and the
  grid saves no layout between queries; column names
  keep their case, and a name with a dot (`n.name`) is a column like any
  other. Clicking a row opens it in full in a drawer: each value whole (a
  node with its id, labels and properties), with **Copy** beside it and
  **Copy row as JSON** at the bottom. In the grid, a node cell shows its
  labels and id (`(Person 1)`), a relationship its type and id (`[KNOWS 10]`), and a
  path its nodes in the order walked, each arrow in the relationship's stored
  direction (`(Person 1)<-[KNOWS 10]-(Person 2)`), inside lists and maps too.
  A reference whose id the reply does not list shows as missing
  (`(missing node 7)`). The node count includes each relationship's two
  ends, even when the query returned only the relationship.
- While a query runs, an edited query can be sent in its place with **Run
  edited query** (or Ctrl/Cmd+Enter); the same text is not sent twice. When
  the node answers it depends on the database, which may still be working
  on the first. **Stop waiting** stops waiting for it. Neither
  cancels the query on the node; an answer that comes later is dropped, so
  an older answer never replaces a newer one. A reconnect or an edit to the
  connection drops it the same way, and says the connection changed.
- A reply without its `rows`, `nodes` and `relationships` lists is shown as
  an answer this tool cannot read, never as zero rows.
- A call that fails before the node answers (a stopped pipeline, a lost
  connection) shows one sentence for the kind of failure, with the
  server's message under it.
- A refused or failed query shows the node's sentence as an error. When the
  sentence names a position (Neo4j, FalkorDB, and AGE syntax errors), the
  editor underlines the word there and puts the caret on it; an edit or a new
  run clears the mark. On FalkorDB 6 only an `Invalid input` or `Unexpected
  clause` error is marked. The node refuses a query whose brackets do not balance
  or whose string, identifier or comment is not closed before any engine sees
  it, and that refusal names no position.
- The editor completes from the node's `get_schema`, asked once when the
  document opens: labels after `:`, `|` or `&` in a node pattern (`(n:`) or
  after `:` in a label check (`WHERE n:`, also inside a `{ }` subquery or a
  list), relationship types after `:` or `|` in a relationship pattern
  (`-[r:`), and the properties of `n`'s labels after `n.` (all of them for
  `(n:A|B)`; every property key when `n` has no label; none for a
  relationship variable, whose keys `get_schema` does not list). These open
  as you type those characters. Read clause words are offered only on
  Ctrl+Space, at a statement start or after a finished expression; nothing
  opens while a word is typed, so Enter after a word starts a new line unless a list opened by `:` `.` `|` `&` is still showing. A name that needs
  quoting is inserted in backticks (Neo4j doubles a backtick inside it); a
  name the engine cannot take (one holding a backtick on FalkorDB, anything
  but a plain name on AGE) is not offered. Nothing is offered inside a
  string or comment. When `get_schema` fails, only clauses are offered. A
  label added after the document opened shows once the document is opened
  again (and, on the node, after `refresh_schema`).
- A result is cut at the node's caps: 250 rows unless the node sets a lower
  one, and 5,000 distinct nodes or relationships. A cut result says which cap
  cut it; a row cut gives the number of rows shown, which can be below the
  row cap when the graph server's own reply limit stopped first.
- A graph node that runs no Cypher (`graph_arango`, `graph_hydradb`, or any
  node whose `dialect` is something else) says it does not speak Cypher, and
  offers nothing to run.
- A node whose `dialect` call fails for any other reason (a timeout, a
  stopped pipeline) shows that error, as a node that cannot be reached. A
  node without the `dialect` tool whose `get_schema` then fails (its
  database is down) shows the `get_schema` error the same way.

## Query tabs

The strip above the query box holds the connection's query tabs. **+** after
the last tab adds one, up to eight per open connection; at eight the strip
says so and **+** adds nothing. Each tab keeps its own Cypher, result and
Table or Graph choice, and a query started in one tab finishes while another
is shown; its announcement names the tab. A tab's close button, or Delete on
a focused tab, closes it; a tab whose text has not been run asks first, the
last tab cannot be closed, and a closed tab's query still waiting for its
answer goes into History as dropped. The arrow keys, Home and End move
between tabs, and the close and **+** buttons are in the Tab order. Saved,
Styles, History, Overview and Write act on the tab in view, and showing
another tab closes the open drawer and the row inspector. Switching tabs
draws a graph result again from its seeded layout, returns the query box to
its starting height, drops the editor's undo history, and drops an Ask still
waiting for its answer along with the question typed into Ask. Tabs are not
kept across a reload.

Two connection documents sit side by side with **Split editor** on the
document tabs, or by dragging a document's tab to an edge of the pane. Drag
the query box's lower edge to give the results more room.

## The graph canvas

**Graph**, beside **Table** above the result, draws the result's nodes and
relationships. The first 300 distinct nodes are drawn, with every
relationship whose two ends are drawn; when the result holds more, a line
says how many of each are shown and **Show more nodes** draws up to 1,000
(focus then moves to that line). If the canvas cannot load, the view says
so and **Try again** loads it again; the Table tab still lists every row.
Each node is a circle in its first label's colour, at its label's size, with
its caption underneath and the label's initial inside, as set in **Styles**.
Unstyled labels keep one colour from query to query; the caption is the
first of `name`, `title`, `label`, `caption`, `fullname`, `username`,
`email`, `id` or `key` the node has, else its first label, else its id. A
node the reply did not list (the end of a returned relationship) has no
label and is drawn in a neutral colour. Relationships between the same two
nodes curve apart, a relationship from a node to itself loops, and each
arrow points in its stored direction. The legend under the canvas lists
each label drawn with how many nodes carry it.

The view fits the graph once its nodes are drawn, and again after **Show
more nodes**; dragging a node keeps it where it is dropped while the Graph
tab is open (switching to Table and back lays the result out again and
closes the inspector). The fit button at the bottom left fits it again.

Clicking a node, or pressing Enter on it, opens the inspector beside the
canvas: the node's labels, its id, every property (text as it is, other
values as JSON) and the relationships drawn for it. Clicking another node
while it is open shows that one. An id is a live handle, not a permanent
key, and the inspector says so.

The keyboard reaches every node (**Keys** lists them):

- Tab moves into the canvas, onto one node, and out again.
- The arrow keys move to the connected node in that direction.
- Home, End, Page Up and Page Down move to the first, last, previous or next
  node, connected or not.
- Enter opens the inspector, Escape closes it, and `?` lists the keys.

## Saved queries and label styles

**Saved** next to Run opens a drawer that saves the query box's Cypher under
a name, and opens, renames and deletes saved queries; opening one over text
in the query box that has not been run asks first. **Styles** opens a
drawer that lists the node's labels from `get_schema` and keeps a colour,
size and caption (one of the label's properties) for each; **Reset styles**
clears them all for the connection. The graph canvas draws them; the table
does not.

Both are kept per connection in your workspace prefs on the server, under
`graph.savedQueries` and `graph.styles`, so they are there after a reload,
in the shell and in the VS Code panel alike. Cypher is stored as typed, never
its results. Each connection is keyed by `${address}:${nodeId}`, so a pipe
published again under a new address leaves them with the old connection.

A change past a bound is refused with a sentence and nothing is written:

- Saved queries: 50 per connection, 16,384 characters of Cypher and 120 of
  name each, 256 KB per connection.
- Label styles: 100 labels per connection, 256 characters of caption,
  64 KB per connection.

When a connection is already over its size (written by another build), a
change that does not grow it, such as a rename to a shorter name or a cleared
style, is still written. The drawers show stored values within the same
bounds, and leave out a saved query whose Cypher is over the cap. Only what
a connection's drawer can show counts toward its limits, so a delete or a
cleared style there always frees space; stored data no drawer shows, such as
a connection left behind by a new address, never blocks a save. When more is
stored than a drawer shows, the refusal says how many to delete or clear.
A save, rename or delete whose write is not kept (no preferences available)
says so instead of reporting it done.

## Query history and Ask

**History** next to Styles opens a drawer listing the queries run on the
connection, newest first, with when each ran and how it ended (rows and the
node's row limit, the node's error, or an answer dropped by Stop waiting, a
newer run, a connection change or closing its query tab). **Open in editor**
puts one back in the query box (asking first over text that has not been
run); nothing runs until you press Run. **Recording** turns keeping runs on
or off for the connection, and **Clear…** forgets them all.

History is kept per connection in your workspace prefs on the server, under
`graph.history`, and the recording switch under `graph.historyRecording`
(written only when you flip it). Cypher is stored as typed, including literal
values, never its results. A connection keeps the 100 newest runs, each
with at most 8,192 characters of Cypher and 1,024 of error, and the whole key
stays within 256 KB; past that the oldest runs are dropped and longer text is
cut, rather than a run refused. A cut entry says so and cannot be opened,
because it is not the query that ran. A run repeated straight after itself
is kept once.

**Ask** above the query box sends a question to the node's `get_query`
tool. The node's LLM writes Cypher from the question and the node's schema
(labels, property names and types, relationship types, and the graph
description if set; no rows), and the node checks it with EXPLAIN without
running it. Cypher the node accepts goes into the query box under a
"Draft from Ask, not run." banner, which clears on the next edit, run or
load; only Run sends it, as `read_query`, like anything typed. When the
query box holds text that has not been run, the replace prompt shows the
Cypher first, so it is seen even if you keep your text. Cypher the
node refused, a prose answer, or a failed call (no LLM connected) is shown as
the node's text and never loaded.

## Overview and export

**Overview** next to Run opens a drawer with what the node's `get_schema`
lists, asked each time it opens: how many labels, relationship types,
property keys and `(type, start, end)` patterns, then each label with its
property keys and each relationship type with the label pairs it joins.
`get_schema` reports no node or relationship counts, so the drawer shows
none. The AGE and FalkorDB nodes list at most 200 labels, and at most 100
relationship types (AGE) or patterns (FalkorDB); when a count reaches that,
the drawer says there may be more.

**Export** on the Graph tab saves the canvas as SVG or PNG. The picture holds
every node drawn (the first 300, or up to 1,000 after **Show more nodes**, as
the line above the canvas says), not only the part in view, with its
relationships, captions and type labels in the current theme's colours. A
PNG is drawn at up to twice the SVG's size; when even a quarter would not fit
in a browser canvas it is refused and the SVG is offered instead. In the VS
Code panel, which refuses downloads, **Copy SVG** puts the SVG on the
clipboard and PNG is off.

The rows go out as CSV or JSON from the results grid's gear menu under
**Table**, written by the shell grid. The CSV header carries the column names;
the JSON keys are positional (`c0`, `c1`, … in column order), since the grid
reads a dotted name such as `n.name` as a nested path. Its CSV guards
spreadsheet formulas: a cell starting with `=`, `+`, `-`, `@`, a tab or a
carriage return is written with a leading `'`, unless it is a plain number.

## Write console

**Write** next to Overview opens a drawer that sends the query box's text to
the node's `execute` tool. `execute` skips the read-only check, runs the
statement at once and commits on its own, so **Run as write…** always shows
the statement and asks first; the app does not tell a write from a read, so
a read sent here is asked about too. The node refuses `execute` unless its
`allow_execute` setting is on (**Allow direct query execution** on Neo4j and
AGE, **Allow Execute** on FalkorDB). After one refusal the button is disabled
with the node's sentence until **Try again**. That is the app's memory of the
refusal, not a permission check: whoever can configure the node can still
turn `allow_execute` on.

A finished write shows how many items it changed (`affected_rows`) and the
first 50 rows it returned, as JSON. The RocketRide Graph (AGE) node does not
count what a write changed, so there the drawer shows only the rows returned
and says the node does not count changed items. A FalkorDB write that
returns more rows than the node's `max_execute_rows` is saved and says only
the first rows came back; Neo4j rolls such a write back and shows its error, except a
batched statement, which commits as it runs. **Stop
waiting**, a reconnect or closing the document stops waiting without
cancelling the write on the node; after a reconnect, and when no answer
comes, the drawer says the write may still have run. A write that answers,
fails or is dropped by a reconnect while the drawer is closed opens it again. Writes are not kept in
History.

## Not here yet

Expanding, collapsing and dismissing nodes, finding a path, inspecting a
relationship on its own are later work.
