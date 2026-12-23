# Vector Explorer

Keep a list of the vector stores in your RocketRide pipelines and see what each
one holds.

Every call travels through the store node of one of your pipelines, so it
reaches exactly the collection that node is configured for, with that node's
permissions. If apps are new to you, read
[Apps](../../docs/public/product/concepts/apps.md) first.

## Before you start

- **A published pipeline with a vector store node**, for example
  [`rocketride_vector`](../../nodes/src/nodes/rocketride_vector/README.md).
- **The node's tools turned on.** The app calls the node's own tools, which
  are off by default (`expose_tools`). A node with them off says so when you
  open its connection.

## Connections

**New Connection** opens a page with a name field and a pipeline picker.
Select a pipeline, choose one of its store nodes with **Use** (a pipeline can
have several), then **Save**. Stores that answer no tool calls, such as a file
store, are not offered. A blank name takes the node's. If the save
fails, the page stays open and says why.

The buttons on a row edit or delete the connection; deleting asks first, and
never touches the store. If the delete fails, the connection stays in the list
with its tab open, and the dialog says why, or the sidebar does if you closed
the dialog. A connection cannot be saved while it is being deleted.

A connection is a name, the pipeline's address and the store node's id. It
holds no secret. The list is saved per user on the server you are connected
to, in `.workspace/rocketride.vector.json`, so it is there after a reload. A
pipeline published again under another address leaves its connections pointing
at the old one: edit them and choose the node again.

## Overview

Click a connection to open its Overview: the number of documents (not
counting the trash), the embedding model and the vector size. The model and
the size are not set until something is stored; **Not known** means the store
holds something but could not say. A store that cannot list its
documents says so instead of showing a count. If the node refuses or cannot be
reached, the page shows why, with **Try again**.

The figures are read when you open the connection and when you press
**Refresh**; the page does not poll.

**Read-only** means the node takes no writes through its tools ("Allow writes
through tools", `allow_write`, is off). The app finds out after each read, by
calling `soft_delete` with an empty list, which changes nothing. If that call
fails for another reason, no badge is shown until a **Refresh** finds out.

## Ask

The **Ask** tab sends a question to the pipeline's chat source and shows the
answer. Press **Ask** or Enter (Shift+Enter starts a new line). The pipeline
decides how it answers and what it looks up; the page shows what comes back.
A question holds at most 8,192 characters.
Each question is asked on its own, without the ones before it. The answer is
not saved: closing the tab drops it.

A pipeline without a chat source takes no questions, and the tab says so. For
one that has both a chat source and a store whose tools are on, see
[`rocketride-vector-agent.pipe`](../../examples/README.md#rocketride-vector-agentpipe).
If a pipeline has several chat sources, the first one is asked; its name and
address are under the page's title.

Answers are drawn as Markdown written by someone else: images show their
description and are never loaded, and HTML shows as text. An answer that cannot
be formatted shows as plain text. If the question is
refused or fails, the page shows why, and **Try again** sends it again.

### History

Under the box is the list of questions asked on this connection, newest first,
each with its time. A question joins it once it was answered or failed; one
whose tab you closed first does not. Click a question to put it back in the
box; nothing is sent until you press **Ask**. The button on a row deletes that
question, and **Clear all** deletes the connection's list after asking.
Deleting a connection deletes its history.

Only the question's text and its time are saved, never the answer. They are
kept per user on the server you are connected to, in
`.workspace/rocketride.vector.history.json`: the last 100 questions of each
connection, with the oldest dropped when the whole file would pass 262,144
characters. The same question asked twice in a row is one entry.

Two windows can be open at once: each change is made to the file as it is at
that moment, so both windows' questions are kept and a deleted one stays
deleted. A window shows the other's changes after its own next change or a
reload.

If the history cannot be saved or read, a line under its heading says why, and
asking goes on; the change is tried again with the next one. A file the app
does not recognise, such as one a newer version wrote, is left as it is.

Only the app reads and writes that file. Where the Ask page is shown outside
it, as in a dev tool, questions stay in memory until the page is reloaded, and
the line under the heading says so.
