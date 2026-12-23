---
title: About these docs
description: Who writes and maintains the RocketRide documentation, which versions it covers, how changes are checked, and how to report a mistake.
---

# About these docs

## What they cover

These docs describe RocketRide engine 4.0 and the 2.0 Python and TypeScript clients. Pipelines in these docs use `"schema": 2`, and API keys start with `rr_`. Every page shows the date it was last updated at the bottom.

## Who maintains them

The RocketRide team writes and maintains the documentation. The source is in the open [rocketride-server repository](https://github.com/rocketride-org/rocketride-server) under `docs/`, and the project is released under the MIT license. Each node page is generated from the README that sits next to that node's code, so the page and the code change together.

## How changes are checked

The docs are built and checked in CI on every pull request into develop that changes them, and again when the change is pushed to develop, which also publishes the site; the build can also be started by hand from Actions. The build checks internal links, that every page belongs to the site navigation, that node READMEs and client docs follow their schemas, and that the copies exported to the packages match their source. See [Contributing](/support/contributing) to add or fix a page.

## Report a mistake

If a page is wrong or out of date, [open an issue](https://github.com/rocketride-org/rocketride-server/issues/new/choose) or ask in [Discord](https://discord.gg/PMXrtenMsY). [Get help](/support/get-help) lists where to ask for each kind of question. For a security problem, follow the [Security Policy](/support/security-policy) and do not post it publicly.
