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

## Documents

The **Documents** tab lists the store's documents, 100 to a page, in the order
of their object IDs: the path each was stored under, its object ID and its
number of chunks. **Previous** and **Next** move through the pages, with the
rows shown and the total between them, such as `101–200 of 1,234`. Documents in
the trash are not listed.

The arrow keys move between the rows. A path or ID that is cut off is whole in
its tooltip. A page is read when you first open the tab, when you move to it and
when you press **Refresh**; the tab does not poll, and going to another tab and
back reads nothing. If documents are added or removed while you page, a row can
show up twice or be passed over: **Refresh** reads the page again. If a
page cannot be read, the tab shows why, with **Try again**, and keeps the rows
it had.

A store that cannot list its documents says so instead.

### Folders

Beside the list are the folders the documents were stored under, taken from the
parts of their paths. A path that documents are stored under lists them, and
**All documents** lists everything again. A folder that only leads to such paths
opens and closes: the store is asked for one exact path, so the app cannot list
a folder together with everything below it. A file that was dropped on a
pipeline is stored under its own full name, so it appears in the rail as an entry
of its own.

Documents without a path are only under **All documents**. The rail reads 1,000
paths and offers **Show more** when there may be others; **Refresh** reads them
again.

### Filter

The field above the list hides the rows on the page whose path and object ID do
not hold what you type. It works on the loaded rows only, and says how many of
them are left: it does not search the store, and another page may hold a match.

Click a row, or press Enter on it, to read the document's chunks: a panel opens
with the document's path and ID, and the text of its chunks, 20 to a page, in
the order of their numbers. The text is shown as the store holds it; HTML and
Markdown in it are not drawn. If the node refuses, for example because the
document was moved to the trash or removed meanwhile, the panel shows only what
the node says. If the call does not get through, it shows why and keeps the
chunks it had. The node reads 10,000 chunks of a document at most, and the panel
says when it stopped there. Escape closes the panel.

### Moving to the trash

Tick the box of a row, or press Space on it, to stage the document. A bar under
the list counts what is staged; **Undo** takes the last one back and **Undo
all** every one. Staged documents stay staged while you page, choose folders,
filter or look at another tab, and are forgotten when you close the connection.
Nothing is sent until you press **Move to trash** and confirm a question that
names each document with its ID: then all of them move in one call, the lists
are read again, and the documents are on the **Trash** tab, where you can
restore them. Until the call is done, the boxes and the pages cannot be changed.
The count on the Overview is read again when you press **Refresh** there. If the
node refuses or cannot be reached, the bar says why and keeps what was staged.
Nothing is removed for good from here: that is only offered on the **Trash** tab.

On a read-only node **Move to trash** is disabled and says which setting to turn
on. The node trims the IDs it is given, so a document whose ID begins or ends
with a space cannot be moved from here.

## Map

The **Map** tab draws a random sample of the store's chunks as marks on a
plane, from the node's `sample` and `project` tools. A sample is
not the whole collection, so the tab says how many chunks were sampled of how
many; those in the trash are not counted. The server computes the places: the app gets
each chunk's document, path, number and place, and no vector or text.

The places are a projection of the vectors onto the two directions in which
the sample varies most (principal component analysis). Much is lost on the way,
and the page says how much of the variation is left. Marks that are close can
stand for chunks that are not alike, and the gaps are not the distances a
search uses.

- **How many**: 500 chunks, or up to 5,000. The server takes fewer when the
  vectors are very wide, and the page then says so.
- **Which ones**: the same sample comes back every time you open the tab, as
  long as the chunks stay the same. **New sample** draws the next one, and
  **Refresh** reads the one shown again. The tab does not poll, and a document
  you move to the trash stays on the map until then.
- **Folders**: a path in the rail draws only the chunks stored under exactly
  that path.
- **Marks**: the eight paths with the most chunks in the sample each have a
  shape and a colour, named under the map; the other paths share a grey dot.

Point at a mark to read its document's path and ID and the number of the chunk;
click it to open the document's chunks, from the first one. The table under the
map lists the same chunks with their places. It can be searched and sorted,
works with the arrow keys, and a click or Enter on a row opens the document too.
There is no zoom, so where many marks overlap the table is the way to a chunk.

A node whose store does not support a map, or whose server is older, offers no
such tools: the tab then says so. A sample with fewer than 3 usable vectors, or
with vectors that are all the same, makes no map, and the tab shows what the
node says.

## Trash

The **Trash** tab lists the documents that were moved to the trash with the
node's `soft_delete` tool, whoever called it: they keep their chunks, but no search finds them. Select rows with their boxes, a click, Enter
or Space, and press **Restore** to put them back, all in one call. The list and
the Documents tab are then read again; the count on the Overview is read again
when you press **Refresh** there. Moving to another page starts a new selection.
If the node refuses or cannot be reached, the tab shows why and keeps the
selection. While a call is on its way, the boxes and the pages cannot be changed.

On a read-only node **Restore** and **Remove for good** are disabled and say
which setting to turn on.

The node trims the IDs it is given, so a document whose ID begins or ends with
a space cannot be restored from here.

### Removing for good

**Remove for good** deletes the selected documents from the store with the node's
`purge` tool, in one call. It cannot be undone. It first names every selected
document with its ID, and its button stays off until you type how many there are.
Leaving the tab closes the question.

The app offers it only on a node that has the tool. It finds out by calling
`purge` with an empty list, which changes nothing, when the tab opens and on
**Refresh**. A store that does not support it, or an older server, has no such
tool: the tab then says so and shows no button. If that call fails for another
reason, the tab says that it could not find out, and **Refresh** asks again. The
app never uses the node's `delete` tool instead, because that one removes
documents whether or not they are in the trash.

- **What the server guarantees**: `purge` deletes only chunks that are in the
  trash at that moment, of exactly the IDs it is given (spaces included). A
  document that was restored or stored again in the meantime keeps its other
  chunks, and the answer names it.
- **What the app relies on**: it sends only IDs that the trash listed, and tells
  what happened from that answer. The documents the store kept are named as not
  removed; the rest are counted as removed. The answer does not tell a document
  that was removed just now from one that somebody else had removed before. An
  answer that does not name the kept documents is shown as a failure.

If the node refuses, the tab shows why and keeps the selection. If the call does
not get through, the store may have carried it out all the same: the tab says so,
and **Refresh** shows what is left. Signing out, or a session that becomes another
person's or organization's, closes the question, clears the selection and leaves
out what becomes of a restore or removal that was on its way; the store may
still carry it out.
