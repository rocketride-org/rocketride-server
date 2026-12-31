---
title: "File Storage (TypeScript SDK)"
sidebar_label: File Storage
description: Read, write, browse, and manage files in your account's server-side store with the RocketRide TypeScript SDK, including binary handles and direct URLs.
sidebar_position: 6
---

# File Storage

Read, write, and manage files in your account's server-side store. All paths are
**relative** to the store root (e.g. `'docs/readme.md'`); `..` traversal is
rejected client-side. A leading `/` or `\` names the same path under the store root
(the server drops it), except for `fsRmdir`, `fsRename`, `fsGetUrl` and `fsReadMany`,
which reject such a path, as the Python client does. On a filesystem store the server
refuses a file or folder name that ends in `.` or a space, and a Windows short name
such as `LOGS~1` or `PROGRA~1.TXT`, because Windows opens them as another name; name
the file by its long name. An S3 or Azure store keeps such a name as a name of its own.
Method tables in the [API reference](/clients/typescript/reference#store-file-access).

## Strings and JSON (start here)

The convenience wrappers manage the handle lifecycle for you:

```typescript
await client.fsWriteString('notes/todo.txt', 'buy milk');
const text = await client.fsReadString('notes/todo.txt');

await client.fsWriteJson('config/app.json', { debug: true });
const cfg = await client.fsReadJson<{ debug: boolean }>('config/app.json');
```

## Write only if unchanged (versions)

Two writers that each read a JSON file, change it and write it back can overwrite
each other. Read the file with its version, and send that version back: the server's
storage refuses the write, atomically, when another writer changed the file in
between. On a filesystem store this holds among the writers that take the store's
lock, which the versioned calls do. A write that does not take it, such as an
unconditional write from an older client, is not ordered against the check and can
be overwritten.

```typescript
import { CommandException } from 'rocketride';

const { value, version } = await client.fsReadJsonVersioned<{ debug: boolean }>('config/app.json');
// Write conditionally only with a version string: absent (a server without versions) would make the write
// unconditional, and null would ask for a create of a file that is there. Stop, or read again, otherwise
if (typeof version !== 'string') throw new Error('config/app.json has no version to write against');
try {
	const next = await client.fsWriteJsonVersioned('config/app.json', { ...value, debug: false }, { ifVersion: version });
	// next: the file's new version, for the following write
} catch (err) {
	if (err instanceof CommandException && err.code === 'STORE_VERSION_MISMATCH') {
		// someone else changed it: read again and decide. The refused attempt wrote nothing
	} else throw err;
}
```

- `ifVersion: 'version string'`: write only while the file is still at that version
  (a file that is gone is a mismatch too).
- `ifVersion: null`: only to create a file that must not exist yet (create once).
- Left out: the write is unconditional, as `fsWriteJson` always was.
- `fsDelete(path, { ifVersion })` deletes only while the file is at that version (a
  file that is gone is a mismatch too). On S3 this is a version check followed by the
  delete, not one atomic step: a writer that replaces the file between the two can have
  its file deleted.

`STORE_VERSION_MISMATCH` speaks for the refused attempt only: that attempt wrote (or
deleted) nothing. It does not prove the caller's bytes were never written: an earlier
request whose answer was lost, or on S3 an earlier attempt of the same call (a retry
after a transport failure), may already have stored them, and another writer may
since have replaced them. Read the file again before deciding.

A version is an **opaque string** (an object store's ETag, a file's modification
time): compare it for equality only, never parse it. On the filesystem backend the
version is the file's modification time: on a volume that keeps coarse times (FAT,
exFAT, some network shares), a file deleted and created again within one tick can
carry the deleted file's version, and a write holding that version is then accepted.
A server that predates
versions answers none: `version` is then absent from the read, the write returns
`undefined`, and `ifVersion` is ignored (the write is unconditional). A write that
returns `null` came from a server with versions that had none to tell for that
write; read the version again before the next conditional write.

## Browse and inspect

```typescript
const { entries } = await client.fsListDir('reports'); // { entries: [{name, type, size?, modified?}], count }
for (const e of entries) console.log(e.name, e.type);

const meta = await client.fsStat('reports/q3.pdf'); // { exists, type?, size?, modified? }
await client.fsMkdir('reports/2026');
await client.fsRename('reports/q3.pdf', 'archive/q3.pdf');
await client.fsDelete('archive/q3.pdf');
await client.fsRmdir('reports/2026', true);
```

`fsRename` moves files or directories (copy+delete on object stores, recursive for
directories).

## Binary I/O (handles)

For large or binary files, use the explicit handle lifecycle — `fsOpen` →
`fsRead`/`fsWrite` → `fsClose`, in up-to-4 MB chunks. `fsClose` must receive the
same mode as `fsOpen`.

```typescript
const { handle } = await client.fsOpen('uploads/video.mp4', 'w');
try {
	const chunkSize = 4 * 1024 * 1024;
	for (let offset = 0; offset < file.size; offset += chunkSize) {
		const chunk = new Uint8Array(await file.slice(offset, offset + chunkSize).arrayBuffer());
		await client.fsWrite(handle, chunk);
	}
} finally {
	await client.fsClose(handle, 'w');
}
```

Read mode's `fsOpen` result also includes `size`; an empty array from `fsRead`
means EOF.

## Batch reads

`fsReadMany(paths)` fetches many small files in **one** round trip (max 256 paths /
32 MiB total per call). Missing or unreadable files come back as per-entry results
(`ok: false` + `error`), never a call failure; results arrive in request order with
`data` as `Uint8Array`.

## Direct URLs

`fsGetUrl(path, expiresIn?, downloadName?)` returns a time-limited HTTP(S) URL for
direct browser access (`expiresIn` must be an integer in seconds: 1 to 3600, default 3600). Cloud backends
(S3/Azure) return a presigned/SAS URL; the local filesystem backend returns a
JWT-signed `/task/fetch` URL. Served **inline** by default — right for
`<img>`/`<video>`/`<audio>` sources. A `/task/fetch` URL serves inline only a PDF, plain
text, or one of a fixed set of image, audio and video formats other than SVG; any other type (HTML,
SVG, XML and JavaScript among them, which would run on the engine's origin) is
served as a download of its stored name, in a sandbox, and every answer carries
`X-Content-Type-Options: nosniff`:

```typescript
const streamUrl = await client.fsGetUrl('uploads/video.mp4', 600);
```

Pass `downloadName` to force a download with that filename via
`Content-Disposition: attachment` — the only reliable way to set the download
filename for cross-origin cloud URLs (where the `<a download>` attribute is
ignored):

```typescript
const downloadUrl = await client.fsGetUrl('uploads/video.mp4', undefined, 'my video.mp4');
```
