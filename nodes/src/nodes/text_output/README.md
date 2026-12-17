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

Configure the SMB server, destination path, user name and password first; anonymization settings only matter when sensitive content should be masked before export.

### SMB destination

The node validates the server name as a hostname or IP address and requires a store path between 3 and 256 characters. The first store-path segment identifies the share; it may be followed by folders. The path cannot be rooted, contain empty or dot folders, or contain `<>:"|?*`.

On the first text a caller sends, the node refuses to run without both a username and a password, then signs in to the server as that user, verifies the share, and checks the full destination path. Use a `DOMAIN\\user` username. Choose a share that the running task can reach.

### Anonymization

The node writes the incoming text unchanged. It is one component of a pipeline and adds no classification of its own, so a configuration with anonymization turned on is refused at validation and at start, in words saying so. To mask sensitive content before export, place the Anonymize node before this one.

## Authentication

A username and password are both required; the username must contain a domain-like prefix and the password may be at most 127 characters. An empty username or password, or one of only whitespace, fails validation and stops the node at start, and no write reaches the share without both: the node never signs in with the engine's own account. The password names no environment variable; it is stored with the pipeline beside its username and server. Every SMB call the node makes names the configured user and runs on a session the node opened for that configuration: each configuration keeps its connections and sessions apart from every other in the process, even one naming the same server and user, and closes them when it ends, or at once when its start fails. The validation probe opens its own session the same way and closes it when the probe finishes, so validation leaves no session behind.

Guest shares are not supported: a share that takes no username or password cannot be written to. An existing pipeline whose username or password is blank now fails at start, where it used to connect with the engine's own account; set both and run it again.

Configuration validation probes the target, and treats the two failure kinds differently. A rejected or expired credential, a share the account may not enter, or a share name that does not exist fails validation, because each is a configuration mistake to fix. A target that is merely unreachable — no route, refused connection, timeout, dropped transport — is reported as a warning and does not reject the configuration: validation also runs on the Platform host, which often has no network path to the customer's share, and a transient failure such as the share being locked by another process is treated the same way. The store path itself is exempt, since it is created on first write; only the share it lives under has to be reachable and permitted.

## Limitations

This node is excluded from SaaS and remote deployments. It opens a direct SMB connection from the running task to the configured server, so the task environment must have network access to that share and the required SMB dependencies; use a deployment located where that share is reachable.

## Notes

### Incremental writes

For each object, the node writes `<store path>/<the object's own path>.txt`, the name's own extension kept (`report.pdf` is written as `report.pdf.txt`, so `report.pdf` and `report.docx` in one folder are two files): a scheme (`rocketride.webhook://`), a drive and leading separators are dropped from the object's path, a character the share refuses becomes `_`, and over-long path components are hash-truncated. Two objects whose paths differ only by such a character (`a:b.txt` and `a_b.txt` in one folder) are therefore written to one file, `a_b.txt.txt`, and the later write replaces the earlier one with no error: keep such names apart at the source. For an object that carries instance tags (a scanned file), it records a transformation key containing object flags, the source change key, and the target file’s modification time and size, and skips the object when that key still matches; an object without tags (a webhook's text) is written each time. Empty text is skipped, while write or SMB errors are stored as the object’s completion error.

## Upstream docs

- [smbprotocol project](https://github.com/jborean93/smbprotocol)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `anonymize` |  |  |  |
| `text_output.password` | `string` | **Password**<br/>Password for the SMB user name above. |  |
| `text_output.server` | `string` | **Server Name**<br/>Host name or IP address of the SMB server hosting the share, e.g. files.example.com or 10.0.0.12. |  |
| `text_output.username` | `string` | **User Name**<br/>User name used to authenticate against the SMB share, with its domain prefix. A user name and password are both required; the node never connects with the engine's own account. |  |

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
