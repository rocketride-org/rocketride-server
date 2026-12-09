---
title: Versioning and Stability
description: How RocketRide's packages are versioned and released, where changes are recorded, and how to report a security issue.
---

# Versioning and stability

## Packages and versions

The server, the TypeScript client, the Python client, the MCP client and the VS
Code extension are versioned and released independently; each has its own
version. We aim to follow [Semantic Versioning](https://semver.org/)
(MAJOR.MINOR.PATCH); the CHANGELOG lists breaking changes.
[RELEASE.md](https://github.com/rocketride-org/rocketride-server/blob/develop/RELEASE.md)
describes how each is built and published. The n8n community node
(`n8n-nodes-rocketride`) is released separately on `n8n-nodes-vX.Y.Z` tags.

## Where changes are recorded

The
[CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md)
follows Keep a Changelog and covers 1.0.3 and 3.3.0 onward, labeled by server
version. Changes that are not released yet are listed under Unreleased.
[GitHub Releases](https://github.com/rocketride-org/rocketride-server/releases)
has every stable release of the server, the clients and the VS Code extension,
and the latest nightly prerelease of each (a new nightly prerelease replaces the
previous one; experimental builds are separate prereleases, each with its own
suffix). The n8n node is published to
[npm](https://www.npmjs.com/package/n8n-nodes-rocketride) only. Stable releases cut by the current
release workflow carry the same notes as the CHANGELOG; older ones, such as
1.0.3, may differ. The CHANGELOG lists breaking changes, so check it before you
upgrade an engine that runs pipelines you depend on.

## Security issues

Report vulnerabilities privately, as described in the
[Security policy](/support/security-policy). The triage and remediation windows
by severity are in
[SECURITY.md](https://github.com/rocketride-org/rocketride-server/blob/develop/SECURITY.md).

## Governance and examples

The project is run under
[GOVERNANCE.md](https://github.com/rocketride-org/rocketride-server/blob/develop/GOVERNANCE.md).
Working pipelines, including agents, are in
[`examples/`](https://github.com/rocketride-org/rocketride-server/tree/develop/examples).

## Related

- [Release notes](/support/release-notes)
- [Contributing](/support/contributing)
