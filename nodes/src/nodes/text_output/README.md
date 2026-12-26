# text_output

A RocketRide target node that writes a pipeline object’s text to an SMB share; choose it when the destination is network storage rather than the engine’s local filesystem.

## About SMB

SMB is the network file-sharing protocol used by this node to reach its target. The implementation connects to the configured server and share through Python SMB client libraries.

## What it does

The node consumes text, writes non-empty output as UTF-8 `.txt` files on the configured SMB share, and produces no downstream lane. It retains the source-derived directory structure and skips unchanged objects, making it appropriate for incremental exports to a reachable share. Choose `local_text_output` instead when the desired destination is the pipeline host’s local filesystem rather than a network server.

## Lanes

| Lane in | Lane out | Description |
| --- | --- | --- |
| `text` | — | Text content to write to the SMB share. |

## Configuration

Name the node's SMB share connection (see [Authentication](#authentication)): it holds the server, the destination path and the login. The node's own settings hold only the anonymization switch.

### SMB destination

The destination is the connection's: its server and its store path, between 3 and 256 characters. The first store-path segment identifies the share; it may be followed by folders. The path cannot be rooted, contain empty or dot folders, or contain `<>:"|?*`. The node checks the server's name as a hostname or IP address, and the store path by these rules, when it starts. One published pipeline serves every caller's own share: each caller's connection names its server and store path.

When the pipeline starts, the node fetches its connection, refuses to run without both a username and a password, then signs in to the connection's server as that user, verifies the share, and checks the full destination path. Choose a share that the running task can reach.

### Anonymization

The node writes the incoming text unchanged. It is one component of a pipeline and adds no classification of its own, so a configuration with anonymization turned on is refused at validation and at start, in words saying so. To mask sensitive content before export, place the Anonymize node before this one.

## Authentication

The node always signs in with an **SMB share** connection (Settings > Agent Connections > Add connection > SMB share), named in the node's settings. The connection holds the SMB server's host name or IP address, the store path on it (the share, then the folder the node writes under), a user name and a password; the login goes only to that server. A username and password are both required; the username must contain a domain-like prefix (`DOMAIN\user`) and the password may be at most 127 characters. An empty username or password, or one of only whitespace, stops the node at start, and no write reaches the share without both: the node never signs in with the engine's own account. Every SMB call the node makes names the connection's user and runs on a session the node opened for that configuration: each configuration keeps its connections and sessions apart from every other in the process, even one naming the same server and user, and closes them when it ends, or at once when its start fails.

Guest shares are not supported: a share that takes no username or password cannot be written to.

Saving the node checks its own settings only: the server, the store path and the login are the connection's, which only a start fetches, so saving never signs in. A store path that breaks the rules above, a rejected credential, a share the account may not enter or one that is not there is reported when the pipeline starts.

## Limitations

This node is excluded from SaaS and remote deployments. It opens a direct SMB connection from the running task to the configured server, so the task environment must have network access to that share and the required SMB dependencies; use a deployment located where that share is reachable.

## Notes

### Incremental writes

For each object, the node writes `<the connection's store path>/<the object's own path>.txt`, the name's own extension kept (`report.pdf` is written as `report.pdf.txt`, so `report.pdf` and `report.docx` in one folder are two files): a scheme (`rocketride.webhook://`), a drive and leading separators are dropped from the object's path, a character the share refuses becomes `_`, and over-long path components are hash-truncated. Two objects whose paths differ only by such a character (`a:b.txt` and `a_b.txt` in one folder) are therefore written to one file, `a_b.txt.txt`, and the later write replaces the earlier one with no error: keep such names apart at the source. For an object that carries instance tags (a scanned file), it records a transformation key containing object flags, the source change key, and the target file’s modification time and size, and skips the object when that key still matches; an object without tags (a webhook's text) is written each time. Empty text is skipped, while write or SMB errors are stored as the object’s completion error.

## Upstream docs

- [smbprotocol project](https://github.com/jborean93/smbprotocol)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `parameters.anonymize` | `boolean` | **Anonymize Classified Information**<br/>Enable it if you want to mask any sensitive data in the text. If you leave it disabled, the text will be output as it is.<br/><br/>For example, if you enable it, then the text "SSN: 064 70 6733" will become "SSN: ***********". If you disable it, the text will remain "SSN: 064 70 6733". | `false` |

## Dependencies

- `cffi`
- `cryptography`
- `pycparser`
- `pyspnego`
- `smbprotocol`
- `sspilib`

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/text_output)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
