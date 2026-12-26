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

### Uploading files

Above the list you can drop files, or click to choose them. They are listed
first and sent when you press **Upload**. They go through a source of the
pipeline, such as its dropper, and are parsed, split and embedded by the nodes
behind it like any other file. If several sources feed the store, you choose
one; none is assumed. A source can feed more than one store, and its files go to
all of them: the note above **Upload** names each by its node ID. A folder
cannot be dropped.

The app offers only sources that take any file and that the server says feed
this store. A source that is wired to nothing takes a file all the same and
stores it nowhere, so the app does not guess: with a server that does not say
which source feeds the store, or a pipeline without such a source, the tab says
so and offers no upload. It asks again when you press **Upload** and on
**Refresh**.

- **Names**: a file is sent under its name, as listed, and what the pipeline
  stores of it goes by that name. If the store has a document of that name, in
  the trash too, what is stored of the file takes its place under the same object
  ID and is not in the trash afterwards. The note names the chosen files whose
  document this page has already read; the store can hold others. Of two chosen
  files with one name, the later one counts.
- **Progress**: a few files are sent at a time, and each shows how far it is.
  When the pipeline is done with a file, the app asks this store for the document
  and says how many chunks it holds under that name. That is not proof that this
  upload stored them: if the store had a document of that name and the file
  yielded nothing, such as a picture without text, the old chunks are still there
  and are the ones counted. If the document is not found yet, or could not be
  read, **Check again** asks once more; some stores show a write only after a
  moment. Other stores the source feeds are not asked.
- **Failures**: a file that fails says why, and the others go on. Choose it
  again to send it again.
- **Cancel** stops one file and **Cancel all** all of them. If the server was
  already finishing the file, it goes through and says so.
- **Part-way**: a store can drop the old chunks of a document with the first new
  ones it takes. After an upload that was cancelled or failed part-way it may
  therefore hold only a part of the file, or still the old document. Send the
  file again to put that right.

An upload goes on while you look at another tab. Closing the connection, signing
out, or a session that becomes another person's or organization's stops it, and
in the last two cases files that were chosen and not sent leave the list. When
all files are through, the lists are read again; the count on the Overview is
read again when you press **Refresh** there.

On a read-only node **Upload files** is disabled and says which setting to turn
on.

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
