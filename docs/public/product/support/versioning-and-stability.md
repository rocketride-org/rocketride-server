---
title: Versioning and Stability
description: How RocketRide numbers releases, where every change is recorded, and how to report a security issue.
---

# Versioning and stability

## Semantic versioning

We aim to follow [Semantic Versioning](https://semver.org/)
(MAJOR.MINOR.PATCH), as set out in
[RELEASE.md](https://github.com/rocketride-org/rocketride-server/blob/develop/RELEASE.md);
the CHANGELOG lists breaking changes. The numbers are meant as:

- MAJOR for breaking API changes.
- MINOR for new features that are backward compatible.
- PATCH for backward-compatible bug fixes.

The server, the TypeScript client, the Python client, the MCP client and the VS
Code extension are versioned independently; each has its own version. The n8n
community node (`n8n-nodes-rocketride`) is released separately on
`n8n-nodes-vX.Y.Z` tags, and its changes, breaking ones included, are in its own
[CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/packages/n8n-nodes/CHANGELOG.md).

## Where changes are recorded

The
[CHANGELOG](https://github.com/rocketride-org/rocketride-server/blob/develop/CHANGELOG.md)
follows Keep a Changelog and covers 1.0.3 and 3.3.0 onward, labeled by server
version. Changes that are not released yet are listed under Unreleased and, one
file for each, in
[changelog.d](https://github.com/rocketride-org/rocketride-server/tree/develop/changelog.d).
[GitHub Releases](https://github.com/rocketride-org/rocketride-server/releases)
has every stable release and the latest prerelease (a new prerelease replaces
the previous one). Experimental builds are also marked as prereleases there, and
a new prerelease does not replace them. Stable releases cut by the current release workflow carry the
same notes as the CHANGELOG; older ones, such as 1.0.3, may differ. Pipelines can change between releases, so check the CHANGELOG before
you upgrade an engine that runs pipelines you depend on.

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
