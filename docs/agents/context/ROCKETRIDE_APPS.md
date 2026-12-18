---
description: "Agent guide to building RocketRide apps: React micro-frontends built in the App Builder, previewed live, then deployed and published from your workspace."
---

# Building RocketRide Apps

The complete guide to building apps for the RocketRide platform in your own
workspace, using the App Builder.

A RocketRide app is a React micro-frontend that the platform shell loads at
runtime. You build it in a folder under `./apps` in your workspace, watch it
live in the App Builder's preview, then deploy versions to the server and
publish them to yourself, your team, or the public store.

**Vocabulary used throughout (these are not interchangeable):**

- **deploy** — ship a snapshot of your app's source to the server, where it
  is built and becomes the next immutable registry version.
- **publish** — bind an already-deployed version to an audience rung
  (`@me`, `@<team>` or `=team/<tid>`, `@public`). Publishing moves a
  pointer; it never rebuilds anything. The retired `@team/<name>` and `@user`
  are refused, naming their replacement.
- **UI component** — a React component (yours, or a stock one from
  `shell`); **pipeline component** — a processing node inside a RocketRide
  pipeline (`ROCKETRIDE_COMPONENT_REFERENCE.md`). This guide always
  qualifies which kind is meant.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [The App Builder](#the-app-builder)
3. [Creating an App: the Scaffold](#creating-an-app-the-scaffold)
4. [The Dev Loop](#the-dev-loop)
5. [The App Manifest](#the-app-manifest)
6. [The App Descriptor](#the-app-descriptor)
7. [AppLayout and Screen Zones](#applayout-and-screen-zones)
8. [Shell Props: What Your App Receives](#shell-props-what-your-app-receives)
9. [Shell Hooks & APIs](#shell-hooks--apis)
10. [The Connection Manager](#the-connection-manager)
11. [State & Persistence](#state--persistence)
12. [Embedding Pipelines](#embedding-pipelines)
13. [The Documents System](#the-documents-system)
14. [The Virtual File System (IVirtualFileSystem)](#the-virtual-file-system-ivirtualfilesystem)
15. [DocExplorer: File Tree Component](#docexplorer-file-tree-component)
16. [DocTabs and DocSplitLayout](#doctabs-and-docsplitlayout)
17. [Cross-App Component Loading](#cross-app-component-loading)
18. [Theming](#theming)
19. [Styles Doctrine](#styles-doctrine)
20. [Build Configuration](#build-configuration)
21. [Deploy and Publish](#deploy-and-publish)
22. [Reference: Complete API Surface](#reference-complete-api-surface)

---

## Architecture Overview

The RocketRide shell is a thin host that loads apps via
[Module Federation](https://module-federation.io/). The shell owns the
frame (app switcher, sidebar chrome, status bar, ALT+D debug panel, and the
account/settings/billing overlays), authentication (OAuth2 — your app never
handles credentials), the shared WebSocket client, workspace persistence
(`.workspace/`), theme management (`--rr-*` CSS custom properties), and the
typed platform event bus (`shell:*`).

Your app is an independent package that exposes one module — an
`AppDescriptor` — through Module Federation. The shell loads it lazily when
the user activates the app, mounts the descriptor's `app` component in the
client area, and your app declares its own layout (sidebar, status bar) from
inside its one React tree with `<AppLayout>`.

```text
┌──────────┬─────────────────────────┬────────────┐
│          │                         │            │
│ Sidebar  │      Client Area        │   Debug    │
│ (yours,  │      (your app)         │  (ALT+D)   │
│ optional)│                         │            │
├──────────┴─────────────────────────┴────────────┤
│ ● Connected    Ready                            │
└─────────────────────────────────────────────────┘
```

Three packages make up your world:

| Import from | What it is |
|---|---|
| `'shell'` | The platform surface: hooks, stock UI components, layout, documents, icons, types. Host-provided at runtime, never bundled. |
| `'rocketride'` | The client SDK: protocol types, enums, constants. The client *instance* always comes from `useShellConnection()`. |
| `'react'` / `'react-dom'` | Shared singletons with the host. |

Your app's `package.json` carries a
`"shell": "file:../../.rocketride/shell/shell.tgz"` dependency — a vendored
copy of the shell's types that the App Builder places in
`.rocketride/shell/` and keeps in sync with the connected server. The
tarball bundles the SDK's types too, so `import type { ... } from
'rocketride'` type-checks with no extra install. At runtime both modules
resolve to the host's live singletons through Module Federation — nothing
platform-side is ever compiled into your bundle. (The SDK also publishes
the same app surface as the `rocketride/app-sdk` subpath for apps built
outside a RocketRide workspace; inside one, import from `'shell'`.)

---

## The App Builder

The App Builder is where you develop, package, and ship an app. Open it by
opening your app's `.rrapp` file — a contentless trigger; everything about
the app (id, name) lives in `package.json`'s `appManifest` block. The
screen is one tab strip with three activity views, the app's `id · version`
in the trailing corner:

| Tab | Question it answers |
|---|---|
| **Design** | Does it look and behave right? (live preview, the console docked under it) |
| **Package** | How is it described, built, listed and reviewed? (side tabs: Identity, Assets, Build, Store, Requirements, Review) |
| **Deploy** | Which versions exist, and who serves which one? |

### Design

The landing tab. One workspace with two pill-switched panes, **Preview |
Components**, and the **console docked under the preview**: console output,
errors, and platform events as one log, opened and closed from the preview
toolbar's `>_` button or the pane's own ✕. Switching a pane never resets the
session — the dev server, watch state, and accumulated feeds persist. Details
in [The Dev Loop](#the-dev-loop).

### Package

How the app is described, built, listed and reviewed, as side tabs:

- **Identity** — display name and description.
- **Assets** — the icon and README (typed or picked, with live preview).
- **Build** — strict type checking and the `include` paths that make the
  server build work.
- **Store** — the public-store paperwork only: billing mode, pricing plans,
  and the store requirements checklist. Personal and team publishing never
  touches it. When every requirement passes it hands you to the Deploy
  tab — submission itself happens there, per version.
- **Requirements** — the readiness checklist: whether the app can build,
  deploy and publish personally.
- **Review** — the conversation with the store review team: the app's
  deployment history as one chronological stream, filtered by version,
  where system events (deploy, publish, submission, verdict) render as
  timeline items and reviewer/developer messages as chat bubbles. The reply
  box posts into the same thread the reviewer reads — you can message the
  review team at any time, before or during a review.

Identity, Assets and Build edit one draft with a Save/Cancel bar; storage is
your app's `package.json` `appManifest` — files are the truth.

### Deploy

The version rail and the "Where this app is live" table. Covered in full in
[Deploy and Publish](#deploy-and-publish).

### The app id and the developer namespace

Your app's files carry only its **slug**: `appManifest.id` in
`package.json`, the `<slug>.rrapp` trigger and the id literal in
`src/AppDescriptor.ts` all say `brandy`, never `acme.brandy`. The developer
namespace is attached by the organization that **deploys** the app: the
registry name becomes `<developerId>.<slug>`, exactly as a pipeline's
registry name is `<developerId>.<pipeId>`. Two organizations can deploy the
same source and each gets its own rail, its own versions and its own
publications; nothing in the file decides whose it is.

Your organization claims its developer id once (an org admin, self-service:
letters and underscores only). While connected to RocketRide Cloud with no
developer id for the organization, RocketRide and the VS Code
extension's tool views (the sidebar's tools, the pipeline editor, the App
Builder, the dev tools) show a page that asks for it in place of their
content; a member is told an org admin must set it, with the admins' names
when the organization's member list can be read. Settings, sign-out and
organization switching stay available, and offline use is not gated
(nothing runs without the server). Deploy refuses with the same message if
it is somehow reached without one. A manifest written under the old rule may still carry
`<prefix>.<slug>`: everything up to and including the last dot is ignored
as if it had never been written, and it is never stored or written back.

The Module Federation container follows the same name: `<developerId>_<slug>`.
A deployed build gets it from the registry row; a dev build gets it from the
host that runs it (the App Builder passes `RR_DEVELOPER_ID` to `rsbuild dev`,
the in-browser build composes it directly), and before your organization has
claimed a developer id the reserved `local_<slug>` applies, so a dev build
never collides with a served one.

---

## Creating an App: the Scaffold

Two rules before anything else:

- **In a local checkout, pnpm is required — not npm.** The local app
  toolchain (the wizard's dependency install, the dev loop's watch
  reinstalls, the workspace linking of the vendored `shell` package) runs
  `pnpm`. Make sure it is
  installed and on PATH (`npm install -g pnpm` once) before creating or
  building an app; running `npm install` in an app folder is never
  correct and can corrupt the workspace layout.
- **Both platform packages are server-vendored — never registry
  versions.** In a local checkout the platform downloads the connected
  server's own `shell` and `rocketride` packages into `.rocketride/shell/` and
  `.rocketride/client/`, and apps pin them by `file:` spec. The npm
  registry's `rocketride` can lag the server badly; never replace either
  pin with a registry install. The server build enforces the same rule on
  its side — deployed apps are always built against the server's own
  platform artifacts, whatever the package.json said.
- **Always create new apps through the scaffold — never hand-create the
  files.** The scaffold carries load-bearing details that are easy to get
  subtly wrong by hand: the pinned Module Federation plugin version, the
  `src/index.ts` async boundary, the jsx-dev-runtime HMR anchor, the
  `emitOnErrors: false` build setting, the `*.pipe` module declaration,
  and the vendored platform-package pins.
  Hand-rolled app folders fail in ways whose symptoms (blank preview,
  frozen HMR, share-negotiation errors) appear far from the cause.
  Every front door renders the identical templates: the App Builder's New
  App wizard (humans), `client.deploy.createApp` (Node.js agents and
  scripts), a `rocketride app create` CLI form for CI pipelines, and any
  scaffold tool your agent host provides. As an agent, use your host's
  scaffold tool when it has one, and the API otherwise.

  **Agent bootstrap in a local checkout — the platform pre-stages
  everything you need.** In any workspace the extension has opened, `.rocketride/client/
  rocketride.tgz` and `.rocketride/shell/shell.tgz` are vendored at boot
  (server-matched when connected, packaged fallbacks offline). Install
  the client from the local tarball — never from the npm registry, which
  lags the server:

  ```bash
  # once, in a workspace with no package.json yet:
  pnpm init
  pnpm add ./.rocketride/client/rocketride.tgz
  ```

  Then everything is API:

  ```typescript
  import { RocketRideClient } from 'rocketride';

  const client = new RocketRideClient();          // ROCKETRIDE_URI / ROCKETRIDE_APIKEY from process.env
  const created = await client.deploy.createApp('reports', {
  	template: 'Blank',
  	displayName: 'Reports',
  	statusFooter: true,
  });
  // created.appId = 'reports', created.folder = 'apps/reports-ui'
  ```

  The scaffold writes the slug alone (no developer id, no publisher) and is
  scaffolding only — nothing deploys until the normal lifecycle
  (`verifyApp` → `addApp` → `publishApp`) runs; the deploy attaches your
  organization's developer id.

The New App wizard is the App Builder's empty state: "New app" opens an
**Untitled** builder document whose body is the wizard (the same pattern as
the pipeline editor's empty-canvas wizard), and creating the app binds that
document to the new app's builder. It collects an app-name slug, a display
name, a template (**Blank** or **Dashboard**), and three frame options that
each toggle a chrome region of the generated app: **sidebar** (two-column
layout with a navigation sidebar), **status footer** (`AppLayout
showStatus`), and **doc tabs** (a document tab strip: Documents +
DocSplitLayout + DocTabs).

The wizard assembles the app id from your organization's developer id plus
the slug, validates it, and writes the app folder under `./apps` in your
workspace. In a local checkout, dependencies install automatically through
one shared `pnpm install` at the workspace root — all apps are workspace
members sharing one `node_modules`.

### The scaffolded files

| File | Why it exists |
|---|---|
| `package.json` | Identity (`appManifest`) plus toolchain pins. `build` runs `tsc --noEmit` **before** `rsbuild build` — rsbuild transpiles without type-checking, so type errors must fail the build rather than sit silent. `@module-federation/rsbuild-plugin` is pinned **exactly** (`2.5.1`): the container must run against the shell's MF runtime generation; a floating range that drifts ahead breaks share negotiation. `@types/node` is a real dependency (the rsbuild config uses `node:fs`/`node:path`). |
| `<name>.rrapp` | The trigger file that opens the App Builder. Contentless — identity lives in `package.json`. |
| `rsbuild.config.mts` | The Module Federation remote build. See [Build Configuration](#build-configuration). |
| `tsconfig.json` | Strict TypeScript. Platform types resolve from the installed `shell` package (the vendored `shell.tgz`). |
| `.gitignore` | App-level ignore (`node_modules/`, `dist/`) so the folder stays self-protecting even copied out of the workspace or git-inited on its own. The workspace root's ignore carries the full set (`.rocketride/`, `.env`, `**/node_modules/`, `**/dist/`); deploys hard-exclude all of it regardless. |
| `icon.svg` | Neutral placeholder so icon readiness starts green and store tiles never render a bare fallback glyph. Replacing it is your first branding act. |
| `README.md` | Ships with the app and appears on its store listing; readme readiness starts green. |
| `src/index.ts` | The Module Federation **async boundary** — its entire body is `import('./AppDescriptor');`. Required so shared modules are negotiated before any app code runs. |
| `src/global.d.ts` | Ambient module declaration for `*.pipe` imports (see [Embedding Pipelines](#embedding-pipelines)). |
| `src/AppDescriptor.ts` | The single exposed module. Starts with `import 'react/jsx-dev-runtime';` — the **HMR anchor**: it keeps the shared JSX runtime referenced even when a save leaves your root component with no JSX. Without it, that update disposes the runtime, no later hot update can bring it back, and every later save silently fails to apply (the frozen-preview bug). Failed builds are covered separately by `emitOnErrors: false` (see [Build Configuration](#build-configuration)). Do not remove it. |
| `src/App.tsx` | Your root component: `<AppLayout>` composed from the frame options you picked, wrapping a starter `Content`. Recompose its props (`sidebar`, `showStatus`) any time. |

---

## The Dev Loop

### Watch

Opening an App Builder panel starts the watch for that app (always — there
is no opt-out setting):

1. **Install** — one `pnpm install` at the workspace root, shared and
   single-flight across all apps. Editing your app's `package.json`
   triggers a reinstall and a dev-server restart automatically.
2. **Serve + rebuild** — `rsbuild dev` runs in your app folder as a
   **passthrough proxy** to the connected server: your app's workspace
   files serve from disk under `/apps/<appId>/dev/**`, everything else
   (auth, the task websocket, other apps) proxies through untouched. It
   rebuilds on every save.
3. **Register** — after each successful rebuild, the preview shell is
   handed the dev entry and your workspace manifest directly
   (`rrdev:registerRemote`), so the preview (and only you) sees the dev
   version — metadata included — with zero server involvement.
4. **Reload** — the preview reloads (debounced) after each successful
   rebuild; hot updates apply where possible, with fallback to a full
   preview reload.

Closing the panel stops the watch (after a short linger so a quick reopen
revives it). The watch status line reports
`idle | installing | building | ok | error`, the last build duration, and
where the dev bundle serves from — every error carries a human-readable
reason telling you what to fix.

### The Design panes

- **Preview** — the live app inside a device frame. Three layouts (desktop,
  tablet, phone), each with five common CSS viewports; the iframe gets those
  exact dimensions so responsive breakpoints fire exactly as on the device.
  Orientation, zoom, fit-to-window; all preview preferences persist per
  workspace and app. The app's own `prefs`/`appState` are not preview
  preferences: they are saved in the connected server's file store under
  the app id; see [State & Persistence](#state--persistence).
- **Components** — the stock UI component gallery: live examples of
  everything importable from `'shell'`.
- **Console** — not a pane of its own but docked under the preview (opened
  from the toolbar), so it never hides the app: your app's console output
  (`console.log` lands here), runtime errors and the platform event feed
  (`shell:*`) as one log.

There is no Code pane: the files are edited where they live (the web
workspace's Explorer and editor tabs, or VS Code's own editors).

### Preview toolbar extras

- **Inherit Auth** — hands the host's signed-in session to the preview, so
  an `authenticated` app renders with a real identity. Uncheck to make the
  preview run its own sign-in cycle (testing the logged-out experience).
- **Theme** — flip the preview between light and dark without touching
  your own shell theme.
- **Reload** — manual preview reload. VS Code has no debug verb for an app
  (no F5 launch); the web App Builder can open the live preview in a
  browser tab of its own, where the browser's devtools debug it.

The preview URL is a deep link into the shell — `?appid=<your.app>&rrdev=1`
served through your app's dev proxy: the same shell your users see, locked
to your app with its dev build registered locally.

### If the preview loops on sign-in

The preview is a real shell session, so an authentication problem looks
exactly like it would for a user: a sign-in screen that keeps coming back.
Work down this checklist:

1. **Check Inherit Auth.** Checked (the default) hands your signed-in
   session to the preview automatically — it should render authenticated
   with no prompt. Unchecked, the preview deliberately boots signed out and
   runs its own sign-in cycle; for an app with `authenticated: true` (the
   manifest default) that means a sign-in screen on every boot — the
   logged-out experience you asked to test, not a bug.
2. **Sign in explicitly if that is what you want.** The Sign In button
   inside the preview always authenticates it, even with Inherit Auth off —
   the checkbox governs *automatic* inheritance only. The sign-in runs
   through the host, so popup blocking cannot strand it.
3. **Suspect a stale host session.** The preview inherits your session
   as-is: if your own sign-in has expired, the handed-over session is dead
   and the preview bounces straight back to sign-in no matter how often it
   reboots. Sign out and back in yourself, then reload the preview.
4. **Reset in order.** Toggle Inherit Auth off and on — every flip pushes
   the definitive session state into the preview and reboots it — then
   Reload the preview (a full dev-session reset), then sign out/in in the
   host.
5. **Reconsider `authenticated`.** If the app should work signed out, set
   `authenticated: false` in the manifest; the preview then renders with
   `isConnected: false` and `identity: null` instead of demanding a
   session.

---

## The App Manifest

Declared in your app's `package.json` under the `appManifest` key. This
metadata is available to the platform without loading your bundle — it
drives the app store listing, authentication gating, packaging, and billing.
The Package tab's side tabs (Store among them) are editors over this block;
you can also edit it by hand.

### Complete field reference

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | `string` | required | The app **slug** (e.g. `brandy`): a letter, then letters, digits, `_` or `-`, no dots. The deploying organization's developer id is attached at deploy (`acme.brandy`); a prefix in the file is ignored. Renaming the slug makes it a different app. |
| `projectId` | `string` | auto | Working-copy GUID stamped when the app is created (New App wizard, `rocketride app create`, `createApp`/`create_app`) or first opened in the App Builder — tells one checkout apart from another. Deploys forward it as provenance and never write it. Leave it alone. |
| `name` | `string` | required | Display name (app switcher, store tile). |
| `description` | `string` | — | Short description for the store listing. |
| `icon` | `string` | — | App-folder-relative icon path (e.g. `./icon.svg`); must live inside the app folder. |
| `readme` | `string` | — | App-folder-relative store README (markdown); must live inside the app folder. |
| `categories` | `string[]` | `[]` | Store filter categories (e.g. `["tools"]`). |
| `mode` | `string` | `'free'` | Billing mode: `'free'`, `'subscription'`, or `'paywall'`. |
| `authenticated` | `boolean` | `true` | `false` lets the app run signed-out (`isConnected: false`, `identity: null`). |
| `shells` | `string[]` | all | Compatible shells: any of `'saas'`, `'oss'`, `'vscode'`. Omitted = all. |
| `include` | `string[]` | — | Extra workspace-relative paths packed into the deploy zip — see [below](#packaging-extra-directories-include). |
| `typecheck` | `boolean` | `true` | `false` = the server build skips the `tsc` gate and deploys even with type errors — a visible waiver, not a default. |
| `billing.plans` | `object[]` | — | Pricing plans for paid modes: `{ nickname, amountCents, currency, interval, metadata? }` (Stripe-shaped). A *proposal* that rides every deploy and goes live when a version is approved for the store. Edited on the Package tab's Store side tab. |
| `contributes.configuration` | `object` | — | Settings declaration in the VS Code `contributes.configuration` shape (below). |

The manifest has no status-bar or header switch: an app shows the status bar
with `<AppLayout showStatus>`, and a `showStatusBar` or `showHeader` key in
the manifest is not read.

Two validators apply to the slug. The scaffold and the New App wizard
require `^[a-z][a-zA-Z0-9_-]*$` (a lowercase first letter: `s3-explorer`,
`app2`). The deploy door and the pre-flight accept any address segment,
`^[A-Za-z][A-Za-z0-9_-]*$`, so a hand-written `Reports` deploys. The store
derives the publisher from the registry name; the manifest never names one.

**Who enforces each billing mode.** The two paid modes are enforced in two
different places, and your app must know which is which:

- `subscription`: the **server** enforces it, before your app is served.
  A user of another organization gets your app's bundle only while their
  organization holds an active or trialing subscription to it. Without one
  the bundle route answers as it does for any app the user cannot open (a
  404), the shell shows the app as `unsubscribed` and opens checkout, and
  none of your code runs. Your own organization is always served its own
  app. There is nothing for your app to check.
- `paywall`: **your app** enforces it. The bundle is served to everyone
  who can open the app, as a `free` app's is, and the server never asks
  for a subscription. Which features are paid is your decision, checked in
  your own code: read the user's status with `useSubscriptions().getStatus(appId)`
  and open checkout with `shell:subscribe`. Anything you ship in the
  bundle reaches a user who has not paid, so keep a paid capability behind
  a call the server can refuse (a published pipeline with its own paid
  listing), never only behind a hidden button.
- `free`: nobody checks anything.

A self-hosted (OSS) server has no store billing and serves every app in
every mode.

### Declaring settings (`contributes.configuration`)

Apps declare user-editable settings exactly like a VS Code extension does —
if you have written one, you already know the shape:

```json
{
  "appManifest": {
    "contributes": {
      "configuration": {
        "title": "Brand Studio",
        "properties": {
          "acme.brandy.maxResults": {
            "type": "integer",
            "default": 50,
            "description": "Maximum results per query."
          }
        }
      }
    }
  }
}
```

Rules and behavior:

- Every key must be prefixed with your app id (`acme.brandy.<setting>`).
- `type` is one of `string | number | integer | boolean`; `enum`,
  `enumDescriptions`, `markdownDescription`, `order`, `required`, and
  `placeholder` refine the control. The display label derives from the
  key, VS Code style (`maxResults` renders as "Max Results") — there is
  no label field.
- Settings render in the shell's Settings overlay, grouped by `title`;
  only user *overrides* are stored (defaults live in your schema).
- Read settings via `useWorkspace().settings` — an *effective* map with
  defaults already merged, keyed by the full dotted key:

```typescript
const { settings } = useWorkspace();
const maxResults = settings['acme.brandy.maxResults'] as number;
```

- The shell owns the control: declare the setting and read the value. Do
  not build a toggle or input for it in your own UI, and do not store it
  in `usePrefs()` — prefs never appear on the Settings page.
- The shell owns the NAVIGATION too: never add a "Settings" entry to your
  app's sidebar, rail, or menus — the platform's sidebar footer already
  opens the Settings overlay for every app, and a second route confuses
  users ("which settings is this?"). If a view genuinely needs a shortcut
  (e.g. next to the feature a setting controls), open the shell's overlay
  instead of rendering anything:

```typescript
import { ConnectionManager } from 'shell';
ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings' });
```
- A fixed set of choices is a `string` with `enum` (rendered as a picker);
  `enumDescriptions` label each choice in order:

```json
"acme.brandy.timeFormat": {
  "type": "string",
  "enum": ["12h", "24h"],
  "enumDescriptions": ["12-hour clock with AM/PM", "24-hour clock"],
  "default": "12h",
  "description": "How times are displayed."
}
```

Adding a setting, end to end:

1. Declare it under `appManifest.contributes.configuration` in your app's
   `package.json`, key prefixed with the app id.
2. Reload the preview. The manifest is read without loading your bundle,
   so a manifest edit is picked up on the next preview reload — the
   setting then appears in the shell's Settings overlay under your
   configuration `title`.
3. Read the effective value with `useWorkspace().settings['<full key>']`
   (defaults already merged). Components re-render when the user saves a
   change — react to the value, never cache it.

Persistence needs an identity: a signed-in user's changes are stored as
overrides in `.workspace/settings.json`; a signed-out session keeps them
in memory only (the Settings page banners this) and they are gone on
reload. The scaffold defaults new apps to `authenticated: true` so
settings persist from day one — opt into `authenticated: false` only for
an app meant to run signed out, accepting session-only settings.

### Packaging extra directories (`include`)

Deploying an app uploads its SOURCE — the server owns the build. The deploy
zip mirrors your workspace tree: the app folder packs at its
workspace-relative position, and any `include` entries pack verbatim at
theirs, so relative references between them (a shared-source tsconfig
mapping, a `file:` dependency) resolve identically after the server unpacks:

```json
{
  "appManifest": {
    "include": ["libs/ui-kit"]
  }
}
```

Entries are workspace-relative paths (files or directories) — no absolute
paths, drive letters, or `.`/`..` segments, and every entry must exist or
the deploy fails. Packing honors your workspace's `.gitignore` plus a
built-in baseline (`node_modules/`, `dist/`, `.git/`): dependency trees and
build output never ship — the server installs and builds from source. The
zipped upload caps at 50 MB; hitting it usually means an over-broad
`include` entry.

**No `.env` files in an app.** The pack (and the server's deploy door
again) refuses any `.env` file it would ship — `.env`, `.env.local`,
`.env.<mode>`, `env.<mode>` (`env.local`), `prod.env`, `x.env.json`,
`.envrc`, `.flaskenv`, anything under a `.env` folder, and the credentials
files `.dev.vars` and `.netrc` — naming the file: remove it or add it to
`.gitignore`. The templates `.env.example`, `.env.sample` and
`.env.template` ship fine, and so does an `.npmrc` that holds registry
settings and no token; an `.npmrc` with an `_authToken`, `_auth` or
`_password` line on any registry is refused the same way, unless its value
is only an environment reference (`_authToken=${NPM_TOKEN}`). The server build runs rsbuild
with `.env` loading off, so a `PUBLIC_*` value in a `.env` file never reaches
the bundle. Keys live in connections, which the app's `.pipe` files name
(`"connection": "<name>"`); public build-time
settings (a feature flag, a public endpoint) go in the app's own source — a
config module such as `src/config.ts` — never in `.env` files.

---

## The App Descriptor

The runtime object your app exposes — the one Module Federation module the
shell loads when the user activates your app.

```typescript
// src/AppDescriptor.ts
import 'react/jsx-dev-runtime';   // HMR anchor — keep this line (see Scaffold)

import type { AppDescriptor } from 'shell';
import App from './App';

const descriptor: AppDescriptor = {
	id: 'brandy',                            // the slug, as in appManifest.id
	name: 'Brand Studio',
	branding: { appName: 'Brand Studio' },
	app: App,                                // the ONE mount point
};

export default descriptor;
```

The full shape:

```typescript
interface AppDescriptor {
	id: string;                     // matches the manifest id
	name: string;                   // display name in the app switcher
	icon?: React.ReactNode;         // optional switcher icon
	branding: ShellBrandingConfig;  // logo + welcome-screen tokens
	/** The app's ONE mount point, rendered raw in the client area. The app
	 * composes its own layout inside with <AppLayout>. */
	app: React.ComponentType<ShellAppProps>;
	/** Optional cross-app component catalog. Never mounted by the shell —
	 * entries are loadable by other apps via useAppComponent(). */
	components?: { [key: string]: React.ComponentType<any> | undefined };
	/** First-party apps only: the `app` value stamped on telemetry instead
	 * of `id`. Ignored for other apps. See Telemetry below. */
	telemetryId?: string;
}
```

Note what is **not** here: there is no separate `Sidebar` mount. Your app is
one React tree; the sidebar and status bar are declared as `<AppLayout>`
props from inside it, so state, module singletons, and callbacks are shared
naturally between sidebar and client area. The `components` map exists only
for [cross-app loading](#cross-app-component-loading).

### ShellBrandingConfig

```typescript
interface ShellBrandingConfig {
	appName: string;                 // Sidebar header text
	logo?: React.ReactNode;          // Expanded sidebar logo
	logoCollapsed?: React.ReactNode; // Collapsed sidebar logo
	iconDark?: React.ReactNode;      // Icon for dark palettes (light-colored)
	iconLight?: React.ReactNode;     // Icon for light palettes (dark-colored)
	icon?: React.ReactNode;          // Generic fallback icon
	welcomeLogo?: React.ReactNode;   // Welcome/loading screen logo
	welcomeTitle?: string;
	welcomeSubtitle?: string;
}
```

Sidebar-header icon resolution order: `iconDark`/`iconLight` (matched to
the active palette), then `icon`, then the manifest `icon` file, then a
2-letter monogram fallback.

---

## AppLayout and Screen Zones

`AppLayout` is the one app-root layout component. Render it as the root of
your `app` mount and declare your layout with props:

```tsx
<AppLayout>...</AppLayout>                          // one column, full client area
<AppLayout sidebar={<Nav/>}>...</AppLayout>         // two columns (sidebar + client)
<AppLayout sidebar={<Nav/>} showStatus>...</AppLayout>  // + status bar
```

```typescript
interface AppLayoutProps {
	sidebar?: ReactNode;    // present = the app has a sidebar; absent = one column
	sidebarViews?: SidebarViewContainer[]; // optional: one activity-rail icon per view; REQUIRED for the rail chromes
	sidebarMode?: 'rocketride' | 'vscode' | 'cursor'; // chrome projection ('vscode' default when sidebarViews is declared; without sidebarViews always the classic column); a non-'default' General > Sidebar user setting overrides it
	showStatus?: boolean;   // show the status bar (default false)
	status?: ReactNode;     // status-bar app slot, after the connection identity; implies showStatus
	statusCenter?: ReactNode; // centred status-bar column (e.g. a mode switch); implies showStatus
	children: ReactNode;    // the client-area content
}
```

Declaring only `sidebar` renders the classic single column (it iconifies
when collapsed). Declaring `sidebarViews` as well renders the VS Code-style
frame instead: a fixed **activity rail** (one icon per `sidebarViews`
entry) beside a **resizable panel** holding your content. The panel header
shows your app's icon and name; the rail's foot carries the account menu
and a Documentation icon. Collapsing closes the panel — the rail never
disappears, and your content is never asked to iconify
(`useSidebarCollapsed()` returns `false` inside the frame; it still
reports real collapse in the compact/mobile drawer). View containers
(`{ id, title, icon, content?, badge?, order?, isDefault? }`)
without their own `content` share the `sidebar` node and read
`useSidebarActiveView()` to switch what it presents; an existing
`ViewMenu` can be projected onto the rail with `viewsFromMenu(menu)` —
an explicit opt-in. `sidebarMode: 'cursor'` swaps the vertical rail for a
horizontal icon strip across the panel top (closed, a slim reopen strip
remains). The status bar's connection identity is stock; your
`status` node follows it, and a `statusCenter` node sits in a centred column.

| Zone | Owner | Content |
|---|---|---|
| **Sidebar** | Shell frame + your `sidebar` node / `sidebarViews` | Activity rail, app-identity panel header, your navigation, account footer |
| **Client Area** | Your app | Whatever you render inside `AppLayout` |
| **Status Bar** | Shell (opt-in via `showStatus`/`status`) | Connection status + your slot, optional centre |
| **Debug Panel** | Shell (ALT+D) | Live log of every `shell:*` event |
| **Overlays** | Shell | Account, Settings, Environment (sidebar footer, or `shell:openOverlay`) |

If you omit `sidebar`, the sidebar zone is hidden entirely and your app
gets the full width.

---

## Shell Props: What Your App Receives

Your `app` component receives exactly two props:

```typescript
interface ShellAppProps {
	/** Whether the RocketRide WebSocket is currently connected. */
	isConnected: boolean;
	/** Authenticated user identity, or null when not logged in. */
	identity: ConnectResult | null;
}
```

Everything else — the client, workspace state, settings, theme — arrives
through hooks imported from `'shell'`.

---

## Shell Hooks & APIs

Import everything from `'shell'`:

```typescript
import { useShellConnection, useWorkspace, usePrefs, AppLayout, Button } from 'shell';
```

### Connection & auth

| Hook/Function | Returns |
|---|---|
| `useShellConnection()` | `{ client, isConnected, statusMessage }` — the primary hook. |
| `useClient()` | `RocketRideClient \| null`, re-rendering on connect/disconnect. |
| `useConnectionStatus()` | `ConnectionStatus` — the full state machine (state, retry attempt, progress message). |
| `useShellApiConfig()` | `ShellApiConfig` — runtime config the host booted with. |
| `useShellApiKey()` | `{ apiKey, loading, error }` — the connection's API key, fetched asynchronously. The only way to reach it: `client.getApiKey()` throws outside the root realm. Engine work needs no key — the client already carries the session. |
| `getClient()` | Non-React access to the client singleton. |
| `useAuthUser()` | `ConnectResult \| null` — current identity (the `AuthUser` type). |
| `useLogout()` | Sign-out trigger. |
| `useSubscriptions()` | `{ desktopApps, isOnDesktop(id), getStatus(id) }` — desktop apps + subscription status, pushed live. |

```typescript
const { client, isConnected } = useShellConnection();

// `client` is a REAL client in every realm, including a VS Code webview —
// its calls ride the shell bus to the host's socket. It is null only before
// the realm has heard from the host.
if (!client) return <Spinner />;        // UNKNOWN — not "disconnected"
if (!isConnected) return <Offline />;   // known to be down
```

**Never render absence as a negative.** `client === null` means *not known
yet*, so `if (!client || !isConnected) return <div>Connecting…</div>` is a
bug, not a shortcut: in a realm that is perfectly healthy it renders
"Connecting…" forever while the status bar says connected. Distinguish the
two states, and give the unknown one a neutral or loading treatment.

The client instance is always the shell's — never construct a
`RocketRideClient` in an app.

### Workspace, prefs, events

| Hook | Purpose |
|---|---|
| `useWorkspace()` | `IWorkspaceContext`: prefs, appState, settings, app manifest, theme control — see [State & Persistence](#state--persistence). |
| `usePrefs()` | `{ getPref, setPref }` — the one-key preference accessor. |
| `useShellEvent(event, handler)` | Subscribe to a typed platform event with automatic cleanup. |
| `useAppComponent(appId, name)` | Load a UI component from another app (or `null` while loading). |

### Utilities

`usePolling(fn, options)` (visibility-aware polling),
`useDebouncedValue(value, ms)`, `useClickOutside(ref, onClose)`,
`useFixedPopupPosition(ref, isOpen, placement)`, `useAnnouncements()`, and
`useSidebarCollapsed()` (collapsed-sidebar detection for components inside
your `sidebar` node).

### Embedding external web content: useIframeBridge

For content that lives outside your React tree — a self-contained HTML
document, a report viewer, a sandboxed visualization — render an `<iframe>`
and wire it with `useIframeBridge(iframeRef)`. The hook installs the
standard shell-to-iframe postMessage bridge on one iframe element: it
bootstraps the content with the current theme, identity, and connection
state, then keeps forwarding platform events for the life of the frame.

```tsx
import { useRef } from 'react';
import { useIframeBridge } from 'shell';

function ReportFrame({ html }: { html: string }) {
	const frameRef = useRef<HTMLIFrameElement>(null);
	useIframeBridge(frameRef);
	return <iframe ref={frameRef} srcDoc={html} style={styles.frame} title='Report' />;
}
```

The bridge speaks a fixed message protocol. Shell to iframe (sent for you):

| Message | Payload | When |
|---|---|---|
| `shell:init` | `{ theme, user, isConnected, apiConfig }` | The reply to `view:ready` — the bootstrap snapshot. `theme` is the full `--rr-*` token map. |
| `shell:themeChange` | `{ tokens }` | The user switched themes — re-apply the token map. |
| `shell:connectionChange` | `{ isConnected }` | The platform WebSocket opened or closed. |
| `shell:login` / `shell:logout` | `{ user }` / — | Identity changed. |
| `shell:event` | `{ event }` | Every raw server push event, forwarded. |
| `shell:viewActivated` | `{ viewId }` | A tab became foreground — do deferred re-layout (canvas restore) here. |

Iframe to shell (handled for you):

| Message | Payload | Effect |
|---|---|---|
| `view:ready` | — | Marks the frame ready; the bridge answers with `shell:init`. Nothing is forwarded before this — early events are dropped, not queued. |
| `view:initialized` | — | The content painted its first themed frame — your cue to reveal the iframe. |
| `shell:logout` | — | Delegates to the shell's real sign-out flow. |
| `shell:openTab` | `{ viewType, label }` | Asks the shell to open a singleton tab. |

Rules that make it work:

- **Use `srcdoc` (or a same-origin URL).** The bridge posts every message
  with the shell's own origin as the target, so a document on a foreign
  origin never receives it — by design: identity and config must not leak
  to third-party pages. `srcdoc` content inherits the parent origin and
  gets the full bridge; a truly external site can still be iframed, but
  only as a plain frame with no bridge.
- **Seed the theme into the `srcdoc` markup.** Waiting for `shell:init` to
  theme the document paints one unthemed frame first. Instead, generate a
  `:root { ... }` style block from the current token map when you build the
  `srcdoc` string — the shell writes every `--rr-*` token as an inline
  style property on the document root, so the current values are trivial to
  read — and use `shell:init`/`shell:themeChange` only to keep them fresh
  afterwards.
- **Hide until ready.** Keep the iframe `visibility: 'hidden'` until the
  content posts `view:initialized`, then reveal (listen for that message on
  `window` yourself — the bridge handles only the cross-cutting messages).
  Never use `display: 'none'` for this: a display-none frame has zero
  dimensions, which breaks any layout measured inside it.

The content side needs no dependencies:

```html
<script>
	function applyTokens(tokens) {
		for (const [k, v] of Object.entries(tokens || {})) {
			document.documentElement.style.setProperty(k, v);
		}
	}
	window.addEventListener('message', (e) => {
		const msg = e.data || {};
		if (msg.type === 'shell:init') {
			applyTokens(msg.theme);
			window.parent.postMessage({ type: 'view:initialized' }, '*');
		} else if (msg.type === 'shell:themeChange') {
			applyTokens(msg.tokens);
		}
	});
	window.parent.postMessage({ type: 'view:ready' }, '*');
</script>
```

Style the embedded document with `var(--rr-*)` exactly as you would in the
app itself and it follows every theme switch live.

---

## The Connection Manager

The typed platform event bus and connection owner. It is a singleton class —
get the instance, never construct it:

```typescript
import { ConnectionManager } from 'shell';

const cm = ConnectionManager.getInstance();
cm.emit('shell:switchApp', { appId: 'acme.brandy' });
const unsub = cm.on('shell:connected', () => console.log('Connected'));
unsub();
```

In React, prefer the hook — it unsubscribes on unmount and always calls
your latest handler:

```typescript
useShellEvent('shell:event', ({ event }) => {
	console.log('Server pushed:', event);
});
```

### Platform events

All events and payloads are defined in `ShellEventMap` (importable as a type
from `'shell'`). The full set:

| Event | Payload | Meaning |
|---|---|---|
| `shell:connected` | `{}` | WebSocket handshake + auth completed. |
| `shell:disconnected` | `{ reason, hasError }` | Connection lost or closed. |
| `shell:statusMessage` | `{ message \| null }` | Transient status bar text. |
| `shell:statusChange` | `ConnectionStatus` | Full connection state machine update. |
| `shell:error` | `{ error }` | A connection attempt or operation failed. |
| `shell:event` | `{ event: DAPMessage }` | Every raw server push event, forwarded. |
| `shell:accountUpdate` | `ConnectResult` | Server-pushed account change. |
| `shell:orgChanged` | `{ orgId }` | Default organization changed (the shell reloads). |
| `shell:servicesUpdated` | `{ services, icons?, servicesError? }` | Pipeline-component service catalog (re)fetched. |
| `shell:appsUpdated` | `{ apps }` | App catalog changed — complete replacement set. |
| `shell:login` | `{ user: ConnectResult }` | Authentication succeeded. |
| `shell:logout` | `{}` | User signed out. |
| `shell:loginRequest` | `{ appId?, register?, auto?, signupProperties?: SignupProperties }` | UI requests sign-in; `auto` is set only by the shell's auth gate. |
| `shell:logoutRequest` | `{}` | UI requests sign-out. |
| `shell:switchApp` | `{ appId, params? }` | Switch the active app; `params` (`Record<string, string>`) are written into the URL before the app mounts (an agent tile opens its host as `{ appId: hostAppId, params: { pipe } }`). |
| `shell:subscribe` | `{ app, plan?, promo? }` | Open subscription checkout; `plan` skips the picker. |
| `shell:unsubscribe` | `{ appId }` | Subscription cancelled — refresh entitlement views. |
| `shell:myApps` | `{}` | Navigate to the My Apps launcher. |
| `shell:openOverlay` | `{ id }` | Open a built-in overlay: `'account' \| 'settings' \| 'environment'`. |
| `shell:sidebarCollapsing` | `{}` | Sidebar is collapsing. |
| `shell:themeChange` | `{ tokens }` | Theme changed; `tokens` is the full `--rr-*` map. |
| `shell:viewActivated` | `{ viewId }` | A view/tab became active — lazy panels init here. |
| `shell:manifestRefresh` | `{ source }` | Server-side app manifest changed (publish, expiry). |
| `shell:telemetry` | `{ event, props, ts, id }` | DEPRECATED — never emitted (the shell owns the telemetry transport; see Telemetry below). Typed only for frozen-floor compatibility. |
| `shell:consentChange` | `{ state, origin }` | The device's analytics-consent state changed ('local' = this tab, 'external' = another tab). |
| `app:statusChanged` | `{ appId, version?, status, notes? }` | Store review status changed. |
| `store:changed` | `{ prefix, paths }` | Files changed under a watched store prefix. |

The event map is the platform's shared vocabulary — it carries platform
events only. For your app's internal communication, use ordinary React
state or your own emitter; do not overload the shell bus.

Optional `signupProperties` is consent-gated PKCE credential context for sign-up requests.
The native auth telemetry facts contain no signup attribution; the encoded credential alone
uses the snake_case `signup_properties` key. See the public Shell API signup attribution guide.

**Telemetry.** The shell owns the ONE product-telemetry transport: the key
arrives from the server's pre-auth probe at runtime (never baked into any
bundle), consent and delivery are the shell's, and the shell reports its own
auth facts (`auth:start` with `is_authed: false`, `auth:complete` with
`is_authed: true`) and consent facts, stamped `app: 'shell'`. Your app
receives a bound reporter from the shell (`useReport()` from `'shell'`) and
calls `report(event, props?, options?)`. Every event is stamped with an `app`
property, fixed at creation: the descriptor's `telemetryId` when the app is
first-party (id `rocketride` or starting `rocketride.`) and the alias matches
`^[A-Za-z0-9._-]{1,128}$`, is not `shell` and is not another registered app's
id. Otherwise it is the app's `id`, with no warning. SDK-generated events
(`$pageleave`, `$web_vitals`, `$autocapture` and the like) carry no `app`.
Events sent through `getConsentedCapture(...).report` are tagged internally
and dropped at send time unless consent is still accepted and no DNT/GPC
signal is on; without consent they are always dropped. Ordinary events are
never dropped for their property names, and apps cannot set the tag. Event
names are your app's own taxonomy. `useConsent()`
reads the visitor's consent state (plus `openSettings()`); with no telemetry
configured on the server, every call is a silent no-op. The old
`cm.drainTelemetry()` / `shell:telemetry` channel is deprecated and drains
empty; no app exposes a `./telemetry` module any more.

### Debug log

Every emitted event is captured in a circular buffer (500 entries) shown in
the Debug Panel (ALT+D) — the fastest way to see what the platform is doing
under your app. Programmatic access lives on the same singleton:

```typescript
const cm = ConnectionManager.getInstance();
const log = cm.getDebugLog();          // DebugLogEntry[]
cm.clearDebugLog();
const unsub = cm.onAny((event, payload) => console.log(event, payload));
```

---

## State & Persistence

Four places hold per-app state. Pick by who changes the value and what it is:

| You want… | Use | Where the user sees it |
|---|---|---|
| A value the **user** chooses (time format, API key, result limit) | A **setting**: declare it in the manifest under `contributes.configuration`, read it with `useWorkspace().settings` — see [Declaring settings](#declaring-settings-contributesconfiguration) | The shell's **Settings page**, under your app's group. Your app renders no control for it. |
| UI state your **app** remembers (selected tab, collapsed section, zoom) | **Prefs**: `usePrefs()` — [below](#prefs--small-ui-preferences) | Nowhere; it just comes back on reload. |
| Anything else your app wants persisted (open documents, layout, drafts) | **App state**: `updateAppState()` — [below](#app-state--your-opaque-blob) | Nowhere; opaque to the shell. |
| Data | The server: pipelines, the file store (`client.fs*`) | — |

The common mistake is storing a user choice in prefs and drawing a toggle
for it in the client area: it works, but it never shows up on the Settings
page. If a human should be able to find and change it, it is a setting.

The shell persists your app's state per user in `.workspace/` on the server:

| File | Contents |
|---|---|
| `.workspace/global.json` | Active app + globally-mirrored prefs (theme, sidebar open) |
| `.workspace/<appId>.workspace.json` | Your app's `{ prefs, appState }` |
| `.workspace/settings.json` | User setting overrides (deltas only — defaults live in your schema) |

**"On the server" means the server the page is connected to**, in the
signed-in user's file store, and the file is named after the app id, not
the version. A page therefore sees the state another page saved only when
both are on the same server, signed in as the same user, under the same
app id:

- **A new version** keeps the state: every deployed version of an app reads
  and writes the same file.
- **The App Builder preview** runs against the connected development
  server (`ROCKETRIDE_URI`), so the `prefs` and `appState` it saves live in
  that server's file store; the published `@me` app lives on the deployment
  target. When those are different servers, each copy keeps its own file,
  and edits in one never show up in the other: not data loss, two files.
- **A working copy under a different slug** than the published app (one
  renamed after it was published) keeps its own file even on the same
  server.
- **Same server, user and app id** (the deployment target is the
  development server): the preview and the published copy read one file
  but nothing syncs. Each page keeps the copy it loaded and writes it back
  whole, so the last save wins: finish in one, close it, then reload the
  other before editing there.

Which user the preview is signed in as is set by **Inherit Auth**: on (the
default), the preview is signed in as the App Builder is; off, as whoever
signs in inside the preview (signed out until then).

Files your app writes itself through the shell connection's file calls (for
example `client.fsWriteJson('reports/q3.json', data)`) follow a different
rule: a plain path is stored under the signed-in user's own root in that
server's file store, with no app id or version in it. A development build
and the published version on the same server and user therefore read
and write the same files, and a file both pages write follows the same
last-save-wins rule.

### Prefs — small UI preferences

`prefs` is a shell-managed bag (active view, theme, sidebar state, plus any
keys you add). Two ways in:

```typescript
// The simple accessor — one key at a time
const { getPref, setPref } = usePrefs();
setPref('zoom', 1.25);

// The full context — batch updates
const { prefs, updatePrefs } = useWorkspace();
updatePrefs({ activeView: 'details' });
```

Prefs persist per user and per app, riding the workspace exactly like theme
or sidebar state — never browser `localStorage`.

Prefs are **not** user settings: nothing you put here appears on the
shell's Settings page. A value the user should be able to find and change
is declared in the manifest instead — see
[Declaring settings](#declaring-settings-contributesconfiguration).

### App state — your opaque blob

`appState` is entirely yours; the shell persists it but never reads it. The
update takes a functional updater:

```typescript
updateAppState((prev) => ({ ...prev, lastQuery: 'foo' }));
```

The Documents system can bind to it for automatic persistence of open
documents and layout — see [The Documents System](#the-documents-system).

### Data in the RocketRide cloud databases

Tables your app's pipelines write with `rocketride_sql`, `rocketride_vector`
or `rocketride_graph` belong to the organization, team or person the node's
`scope` names, resolved for each request, never to the app:

- Each organization has one database shared by its members, plus one per
  team and one personal database per member. The node's `scope` picks one:
  `@org` (the default, and what `""` is read as) the caller's organization,
  `@team` the caller's default team, `@<team name>` a team the caller is a
  member of, and `@me` the caller's own. A store app's pipelines run in the organization of
  the person using the app, so its data lands in that organization's
  databases, never the publisher's. Full table: ROCKETRIDE_COMPONENT_REFERENCE.md,
  "RocketRide Cloud Database Nodes".
- The server runs every statement; no connection string reaches the task or
  the app.
- There is no database or schema per app: every app using the same database
  can read, change and drop the other apps' tables in its `public` schema, so
  prefix your table names.
- Uninstalling the app, or ending its subscription, leaves its tables in
  place. Only a member leaving, a team being deleted or an organization being
  deleted retains a database; after 30 days it is dumped and deleted.
- An open transaction holds one of the database's server connections until
  it ends; one operation runs 30 seconds at most and one result holds 1 MiB
  and 25,000 rows at most; there are no storage, table or query-rate quotas. Backups cover the whole cluster
  only, and there is no export: read data out through the nodes.

Full rules: https://docs.rocketride.ai/operate/cloud-databases

### The two-phase startup: `seeded` vs `loaded`

1. **Seeded** (`seeded = true`, `loaded = false`): the workspace holds
   hardcoded defaults. Happens immediately, before authentication — the
   shell renders at this point so unauthenticated apps can display.
2. **Loaded** (`loaded = true`): the connection is up and persisted state
   has been read from `.workspace/`, overwriting the defaults.

Unauthenticated apps (`authenticated: false`) can render on seeded state —
design for `isConnected: false` and `identity: null`. Apps that depend on
persisted state should gate on `loaded`:

```typescript
const { loaded } = useWorkspace();
if (!loaded) return <div>Loading workspace...</div>;
```

Persistence is safe by construction: debounced saves (500 ms) only start
once `loaded` is true, so seeded defaults never overwrite persisted data.

### The rest of `useWorkspace()`

The context also exposes `activeAppId`, `appManifest` (all registered
apps), `loadedApps` (loaded descriptors), `loadApp(appId)`, `appLoading`,
`settings` / `settingsOverrides` / `updateSetting(key, value)`,
`themeOptions` / `setTheme(themeId)`, and `emit`/`on` (delegating to the
connection manager).

---

## Embedding Pipelines

Apps ship pipelines as `.pipe` files (JSON) in their source and run them
through the shared client by reference: `use({ app: { pipe } })` names the
file by its path from the app's folder, and the server loads it from the
app's deployed version. Each node that takes a connection names it in the
pipe (`"connection": "OpenAI"`), and the run finds that name for the person
running the app: their own, else their home team's, else their workspace's.
An app published by another organization asks the person (or their admin)
for consent before its first run. See "Running an app's own pipe by
reference" in `ROCKETRIDE_typescript_API.md`:

```typescript
import { useEffect, useState } from 'react';
import { useShellConnection } from 'shell';

// The app's own pipe, by its path from the app's folder.
const SUMMARIZER = { pipe: 'pipelines/summarizer.pipe' };

// Your app's client: the run carries your app's id (appId) and the version the shell
// loaded without you passing them. The client is null while the shell is still
// connecting, so the effect starts the run once
// the connection is up (and again after a reconnect), and keeps the control id for the
// calls that follow (send, pipe, terminate). Render the disconnected state meanwhile.
// A start the server refuses lands in `error`: show it with a Retry that bumps `attempt`,
// which runs the effect again.
const { client, isConnected } = useShellConnection();
const [token, setToken] = useState<string | null>(null);
const [error, setError] = useState<string | null>(null);
const [attempt, setAttempt] = useState(0);
const retry = () => setAttempt((n) => n + 1);
useEffect(() => {
	if (!client || !isConnected) return;
	let cancelled = false;
	setError(null);
	client
		.use({ app: SUMMARIZER, useExisting: true })
		.then((started) => {
			if (!cancelled) setToken(started.token);
		})
		.catch((err: unknown) => {
			if (!cancelled) setError(err instanceof Error ? err.message : String(err));
		});
	return () => {
		cancelled = true;
	};
}, [client, isConnected, attempt]);
```

Sending the pipeline itself (`use({ pipeline })` with the `.pipe` imported
as JSON, which the scaffold's rsbuild config and `src/global.d.ts` allow)
still runs, as a control of its own that a by-reference run never shares,
but it is not verifiably the app's pipe.

### Your app id: `appId`

Every `use()` and every spec `submit()` your app makes carries the app's own id
as `appId`, and the shell adds it for you. The client your components get from
`useShellConnection()` or `useClient()` is your app's: on a spec call that sets
no `appId` it adds your app's registry name. That holds in your sidebar and
status bar too (the nodes you hand `AppLayout`). A call's own `appId` always
wins.

- **When you pass it yourself.** A client from `getClient()` or
  `ConnectionManager.getInstance().getClient()` is the shared client itself and
  adds nothing: it sees no React tree, so it cannot tell which app is calling.
  Code that starts pipelines outside React either takes the client your root
  component got from `useShellConnection()`, or passes
  `appId: useWorkspace().activeAppId`, read once in your root component and
  handed down. Pass it only when it is a registry name: a `local.<slug>`
  preview (below) has none, so leave `appId` out there, as your app's client
  does.
- **What the id is.** Your app's registry name, `<developerId>.<slug>`
  (`acme.brandy`): the name the shell loaded it under. It is the deployed name,
  so the same source deployed by two organizations runs under two ids, and a
  dev preview runs under the id of the organization developing it. A preview by
  an organization that has not claimed a developer id loads as `local.<slug>`,
  which is never stamped: its runs need a developer id of the organization's
  own, like any call made outside an app. Never hard-code the slug from
  `AppDescriptor.ts`: a bare slug is refused (`TASK_INVALID_ARGUMENT`,
  `field: 'appId'`).
- **What it does.** It attributes the run's usage to your app: on RocketRide
  Cloud that is what pays your organization its usage share. It is
  attribution only. The server checks that the id is well formed and nothing
  else, and the user's organization pays for the run exactly as without it;
  your own organization's usage of your own app earns nothing.
- **It runs in your namespace.** With `appId` the task address is
  `<your developerId>.<pipelineId>.<source>` whoever the user is, so a user
  whose organization has never claimed a developer id can run your app's
  pipeline. Without `appId` that same call is refused for the missing
  developer id, which is the usual reason a store app works for its author and
  fails for its first customer: check that every run goes through your app's
  client or passes the id.
- **Named pipelines need none.** `submit({ name })`, `send()` and `pipe()` on an
  address run a published pipeline, and its usage is attributed to that
  publication, whoever calls it. Your app's client leaves a name call alone, and
  an `appId` passed there is ignored (`submit` lists it in `ignored`).
- **One control per app.** A control started for your app is your app's alone:
  `useExisting` attaches to it only with the same `appId`, and `getTaskToken()`
  does not find it. Recover the control id after a reload by calling
  `use({ app: { pipe }, useExisting: true })` again through your app's client,
  which returns the live control.

### Your app's own pipe, by reference: `app`

Instead of sending the imported pipeline, your app can name one of its
deployed `.pipe` files: `use({ app: { pipe: 'pipelines/summarize.pipe' } })`
(also `submit` and `validate`). The server loads the pipe from a deployed
version of your app that it serves the user, so each node finds the
connection its pipe names among the user's own, their home team's and their
workspace's. In an app loaded from a deployed
version, your app's client fills `appId` and the version the shell loaded.
The full rules are in `ROCKETRIDE_typescript_API.md` ("Running an app's own
pipe by reference").

- **In a dev preview, name the version yourself.** The server serves pipes
  by reference only from deployed versions and holds no dev state. A dev
  preview (App Builder, an `rrdev` page) runs code from no registry version,
  so your app's client has no version to fill and refuses `app` without one,
  before any request. To try a by-reference run from a preview, pass a
  deployed version the server serves you:
  `use({ app: { pipe: 'pipelines/summarize.pipe', version: 7 } })`. The pipe
  that runs is that version's, not your workspace's edits; to run your
  edits, send the pipeline (`use({ pipeline })`).
- **A `local.<slug>` preview runs by body only.** A preview by an
  organization with no developer id has no registry name, so it has no
  deployed app to name: run its pipes with `use({ pipeline })`.

The browser has no filesystem: a run that sends its pipeline's body passes
`pipeline:` (the imported object), never `filepath:` (Node-only). A run
by reference passes `app:` instead, as above. Read
`ROCKETRIDE_PIPELINES.md` and `ROCKETRIDE_COMPONENT_REFERENCE.md`
before authoring the `.pipe` content itself, and
`ROCKETRIDE_typescript_API.md` for the full client reference.

**Catalog nodes only.** A store app's pipelines may use only catalog nodes:
the nodes that ship with the engine (`nodes/src/nodes` in the server repo;
the node catalog on the docs site). A custom node (published to one
server with `rocketride deploy add <node>.rrnode --kind node --deploy-to @me`,
or read from the node sources a server is started with, `--nodes=<folder>`)
exists only on that server. Without `--deploy-to` the upload is a version
no audience is served: a pipeline that names the node is refused until
the version is published to one (`@me`, a team, `@public`). A node folder
written by hand into the engine's own `nodes/` directory is not a way to
add a node: that directory holds the nodes runs download from the server,
and a hand-written folder there is read only by a task on the engine's host
that is served a node of the same name, in place of the served version.
RocketRide
Cloud loads none, and also refuses the few catalog nodes marked `nosaas`,
so being in the catalog is necessary, not sufficient. Store reviewers
reject a submission whose pipelines reference a provider outside the
catalog, and nothing before review checks it: the Package and Store
preflights do not read `.pipe` providers, and
`.rocketride/services-catalog.json` mirrors whichever engine the workspace
last synced from, local nodes included, so on a self-hosted engine with
custom nodes that file is not the catalog. Decide this before building.
If the catalog has no node for a step, keep that logic in the app (the app
already sends documents, controls pipes and makes decisions), or give an
agent step bounded Python through `tool_python` (sandboxed: allowlisted
imports only, no network, filesystem or subprocess access). Only a step
that must run inside the engine is a candidate for a catalog node, and
that goes through an issue in the server repo, not into the app. Never
scaffold a custom node for a store app.

### Secrets and configuration

No key ever ships inside your app bundle or `.pipe` file. A node that needs
a key names its connection in the `.pipe` (`"connection": "<name>"`, by
convention the type's standard name); your app's pipe, run by reference,
finds that name for the person running it. Deploying the app refuses a pipe
in which a node that takes a connection names none, naming the file and the
node. The server records what the app uses (each connection's type and name,
per pipe) in the version's `uses`; the app's store page ends with "What this
agent uses", and publishing answers `unavailable` for the connections the
audience does not have. Every other setting (model, URL, collection, prompt) is
written in the node's settings; a value that should vary per request is a
pipeline parameter, passed per call with `submit`/`pipe`/`send` params, and
only for a field the node marks as a parameter, never a secret. Nothing fills
a `${ROCKETRIDE_...}` placeholder: it is text like any other in its setting
(a setting that takes a number refuses it).

### Token management

`use()` starts (or attaches to) a pipeline task and returns its `token` —
the CONTROL ID, the handle for everything that follows. It is opaque and
transient: valid for the life of the control, dead once the control stops,
and kept by a restart. Never persist it (not in storage, not in a URL);
recover it after a reload as shown below. The task address
`developerId.pipelineId[.source]` rides beside it as `address` and is the
stable identity. The spec's `project_id` is required.

```typescript
// Start once, reuse: your app's own pipe runs by reference, and your app's client
// fills appId and the version the shell loaded (appId is refused beside app).
// useExisting attaches to the by-reference control already live for the pipe.
const app = { pipe: 'pipelines/summarizer.pipe' };
const { token } = await client.use({ app, useExisting: true, ttl: 900 });

// Recover the control id after a reload: the same call returns the live control.
// (getTaskToken({ projectId, source }) finds a task started WITHOUT an appId only.)
const again = await client.use({ app, useExisting: true, ttl: 900 });

// Pre-flight check and stop. restart() refuses a by-reference run (its pipeline is
// the version's): terminate it and use({ app }) again.
await client.validate({ app });
await client.terminate(token);
```

`use()` is expensive — start the pipeline once per session and keep the
token; never start/stop around every request. `ttl` controls the idle
shutdown window (`0` disables the timeout; the default is 15 minutes).
The idle clock restarts on pipeline data requests, on `apaevt_*` events
from the pipeline, on a `use()` that returns the live task (the same spec,
or `useExisting: true`) and on a `restart()`. Status polling, raw stdout,
and debugger events do not reset it. The task stops after approximately
`ttl` seconds without that activity, and its billing ends when the task
stops. The server checks a task's idle time when its `ttl` runs out, so
the stop begins within a fraction of a second after `ttl`, never before
it. A data request still in flight is never stopped: the task is looked
at again one `ttl` later, and the idle clock starts over when the request
ends, so `ttl` does not bound how long one request runs or what it costs.
A request counts as in flight once its engine is ready for it. One sent
to a task whose engine is being started again, or is waiting out a restart
or a drain, is not in flight during that wait: if the task's remaining
idle time runs out first, the task ends and the request fails with
`TASK_ENGINE_UNAVAILABLE`. The token you hold names that ended task and
is refused from then on ("not your control, or it no longer exists"):
call `use()` again and send the request with the token it returns.
A long step that emits nothing after its request has returned can still
hit it: size `ttl` to your longest quiet step.

### One task for everyone vs a task per user

A control's identity is owner + rung + `project_id` + the resolved
configuration — and when your app calls `use()`, the owner is the signed-in
**user**. So every user of your app gets their own control of the pipeline,
automatically, and a control id never crosses user boundaries: a request
naming another user's id is `permission_denied`. The same spec from the same
user reuses the live control (the same id comes back); a spec whose
configuration differs under the same `project_id` is a second control on the
same engine. `useExisting` attaches to the control already live for the
`project_id` whatever its configuration (a reload, a second tab, a second
component).

To run two instances of one pipeline for the same user at once (a second
tab, say), give each `use()` its own `token` option: it overrides the
pipeline-id segment of the address (`developerId.<token>.source`), so each
instance is its own `project_id` with its own control id. The value is a
name inside your own namespace, not a credential (one segment of letters,
digits, `_` and `-`); authority comes from the account on the request.
`getTaskToken()` is keyed by `projectId` and source, so look each instance up
by the segment you chose. Monitor by control id (`{ token }`) to watch one
instance; a project/source subscription sees every instance of that
identity. The run log is not built for two instances of one identity; treat
it as unreliable.

**Per-user tasks (the default, and the only behavior `use()` can produce):**

- Isolation — whatever state the pipeline holds in memory (accumulated
  documents, warm models, conversation state) belongs to that user alone.
- Cost — each user's task runs and bills under their own identity, on its
  nodes' connections.
- Cleanup — each instance idles out on its own `ttl`; `terminate(token)`
  ends only that user's instance. Pass `useExisting: true` routinely so a
  reload re-attaches instead of erroring while the previous instance lives.

**One shared task for all users** is a *deployed*, team-owned pipeline, not
an app-embedded one: deploy the pipeline as its own `kind: 'pipe'` project
and point a team at it (see 'App pipes cannot be scheduled' below and the
SDK deploy docs). The team's run is a single instance; your app addresses
it by adding the `teamId` scope when resolving the token:

```typescript
const token = await client.getTaskToken({ projectId, source: 'webhook_1', teamId });
if (token) await client.send(token, data, undefined, 'text/plain');
```

Or send to the team's publication by a rooted address, which pins the rung
and never falls through (there is no per-call `team` option):

```typescript
await client.send('=team/<tid>/acme.docBrain.webhook_1', data, undefined, 'text/plain');
```

- Shared state — one instance serves every caller; anything the pipeline
  accumulates is visible to all of them.
- Cost and lifecycle — the run bills to the owning team, resolves the
  team's environment, and outlives any one user's session; restarting or
  terminating it affects everyone at once. Shared runs do not inherit the
  default development idle timeout. A scheduled run can have an explicit
  `ttl`; a manual `deploy.run` has no timeout and can remain running, and
  billing, until the pipeline finishes or someone terminates it (see
  'Lifecycle and cost' below).

**Choosing:** per-user when the pipeline holds per-user state or cost
should follow the user; shared when the pipeline is a service — one big
index, one warm model — whose state and cost belong to the team. When in
doubt, start per-user: it is what you get by writing nothing.

### Sending data and streaming results into your UI

- `client.send(token, data, objinfo?, mimetype?, onSSE?)` — for pipelines
  whose source pipeline component is `webhook` or `dropper`;
  `client.sendFiles(files, token)` for parallel file upload.
- `client.chat({ token, question, onSSE })` — for a `chat` source pipeline
  component.
- `onSSE: (type, data) => Promise<void>` fires for each server-sent event
  while the request is in flight (token-by-token AI output) — stream it
  straight into React state:

```typescript
const response = await client.chat({
	token,
	question,
	onSSE: async (type, data) => {
		setStreamText((prev) => prev + String(data.text ?? ''));
	},
});
```

Server push events (task status, custom pipeline-to-UI messages) arrive on
the shell bus — subscribe with `useShellEvent('shell:event', ...)`; see
`ROCKETRIDE_OBSERVABILITY.md` for the event taxonomy.

### Showing a useful error state when the pipeline fails

Failure surfaces on three levels — a robust app handles all three:

**1. The request you just made.** `send()`, `sendFiles()`, and `chat()`
throw `PipeException` (importable from `'rocketride'`) when the server
reports a pipe failure; most other calls throw errors carrying the
server's message. Catch at the call site and turn the failure into state:

```typescript
import { PipeException } from 'rocketride';

try {
	await client.chat({ token, question, onSSE });
} catch (err) {
	setError(err instanceof PipeException
		? 'The pipeline rejected the request — it may have failed mid-run.'
		: String((err as Error).message ?? err));
}
```

**2. The task itself.** `getTaskStatus(token)` is the ground truth for a
pipeline that died *between* requests: `completed` flips true once the run
is over, `exitCode !== 0` (with `exitMessage`) means it did not end well,
`errors` carries the most recent error lines (capped at 1000), and
`serviceUp: false` on a pipeline that should be waiting for requests means
it cannot serve.

**3. Live signals.** Add a monitor on the token and watch the shell bus:
`apaevt_status_update` events stream the same status fields (errors and
exit code included) while the task runs, and an `apaevt_task` event with
`action: 'end'` that you did not cause — no `terminate()`, no TTL you
expected — is your cue to check the status and show the error state. The
end event's body carries `reason: 'ttl'` when an idle timeout or a run
window ended the task, so you can show "stopped by its time limit" instead
of an error:

```typescript
useEffect(() => {
	if (!client || !token) return;
	client.addMonitor({ token }, ['task', 'summary']);
	return () => { client.removeMonitor({ token }, ['task', 'summary']); };
}, [client, token]);

useShellEvent('shell:event', ({ event }) => {
	const e = event as { event?: string; body?: { errors?: string[] } };
	if (e.event === 'apaevt_status_update' && e.body?.errors?.length) {
		setError(e.body.errors[e.body.errors.length - 1]);
	}
});
```

**The error UI.** Use the stock components rather than inventing one, and
keep the project identity around so recovery is one click —
`client.restart({ token, projectId, source, pipeline })` puts the pipeline back on
the same control in a single round trip, and its next request starts a fresh engine:

```tsx
if (error) {
	return (
		<EmptyState
			title='The pipeline stopped unexpectedly'
			description={error}
			action={<Button onClick={retry}>Restart pipeline</Button>}
		/>
	);
}
```

Reserve `EmptyState` for a dead pipeline that blocks the whole view. For a
degraded-but-serving pipeline (errors accumulating while requests still
succeed), render a `<Banner variant='error'>` above your content instead of
replacing it.

### App pipes cannot be scheduled

A pipeline embedded in your app exists only inside your bundle — it runs
when your code calls `use()`. Schedules (cron runs) are a feature of
pipelines *deployed to the server* as their own `kind: 'pipe'` projects via
the deploy registry. If part of your app should run on a schedule, deploy
that pipeline separately and manage it through the deploy API
(`client.deploy.*` — see the SDK docs); your app can still observe its runs
and read its outputs.

### Lifecycle and cost: bundle and `use()` unless it is a service

The default for an app's pipeline is the bundled one: the `.pipe` lives in
the app folder, ships with the app so the app and the pipeline always
match, and your code starts it with `use()`. With the default timeout, each
user's instance stops by itself when idle. Reach for a team deployment
when the pipeline is a service shared by a team. To limit a scheduled
run's lifetime, configure its `ttl`: deployed runs do not inherit the
default development timeout.

| How the run started | When it stops | Who pays |
|---|---|---|
| `use()` from the app | finishes, is terminated, or reaches approximately `ttl` seconds without a pipeline data request or `apaevt_*` event (default 15 minutes; `0` disables timeout) | the signed-in user's development team |
| A schedule (`deploy.setSchedule(..., { ttl })`) | finishes, is terminated, or reaches its configured `ttl`, counted from the last pipeline data request; omitted or zero `ttl` disables timeout | the deployment's billing team |
| `deploy.run(projectId, sourceId, teamId)` by hand | no timeout: it runs until the pipeline finishes or someone with `task.control` on the deployment's team calls `terminate(token)` with the token `deploy.run` returned. Disabling the deployment refuses new runs but does not stop one already going | the deployment's billing team |

A long-lived pipeline started with `deploy.run` can keep running and
billing indefinitely: a manual run ignores the schedule's `ttl`, even
when a schedule exists. It ends when the pipeline finishes or the task is
terminated. To apply a configured timeout, start it through its schedule
(see 'The team-service pattern' below). The scheduled timeout counts
from the last pipeline data request; emitted events do not reset it. A
long processing step can therefore be cut off even while emitting events,
once the request that started it has returned; a request still in flight
is never stopped, however long it runs (a request still waiting for its
engine is not in flight yet and can expire with the task, as above).
The timeout is checked as described above: the stop begins within a
fraction of a second after it. The `apaevt_task` end event carries `reason: 'ttl'`
when a timeout ended the run. An absent reason does not establish a crash:
normal completion can also omit it. Check task status and exit information
to distinguish other outcomes.

### The team-service pattern: addressing a scheduled deployment

For a scheduled service shared by a team, deploy the pipeline as its own
`kind: 'pipe'` project. The app **addresses** the running task instead of
starting its own. Cron determines the start; `ttl` does not guarantee a
fixed closing time because pipeline data requests extend it. The pieces:

- **Identity without drift** — import the `.pipe` for its `project_id` (the
  scaffold's build treats `.pipe` as JSON) and address the service as
  `{ projectId, source, teamId }`. The import is identity only — the app
  never calls `use()` on it. A Node SDK deploy (`addApp`) packs the
  pipeline folder with the app as provenance when `appManifest.include`
  lists it. The App Builder's deploy packs only the app folder and skips
  `include`; there, keep the `project_id` as a constant in a `.ts` module
  inside the app folder.
- **Store the team NAME in settings, resolve the id at runtime** — names
  are portable across environments; a team GUID baked into a settings
  default dies on any other server. Resolve through the identity payload:

```typescript
import filePipe from '../../../pipelines/file-to-text.pipe'; // identity only
const PROJECT_ID = String(filePipe.project_id);

const teamName = String(settings['acme.droptext.teamName'] ?? 'Prod');
const team = identity?.organization?.teams.find(
	(t) => t.name.toLowerCase() === teamName.toLowerCase(),
);
const token = team
	? await client.getTaskToken({ projectId: PROJECT_ID, source: 'webhook_1', teamId: team.id })
	: null;
```

- **No token = offline, and say so** — `getTaskToken` returning nothing is
  the NORMAL state outside the service window; it is also what "the run
  ended", "nothing is deployed", and "not entitled" look like (the
  resolution carries no reason). Render an honest offline state with a
  retry action — never treat it as an error.
- **Poll; there is no push** — no event announces a scheduled run starting
  or its ttl ending. Re-check on a modest interval (30–60s) so the status
  badge flips at 09:00, and re-resolve immediately before each upload — a
  cached token can belong to a run the schedule has since ended.
- **Render service hours from the deployment, not a string literal** — when
  the signed-in user's team permissions allow it,
  `client.deploy.get(projectId, teamId)` returns the live `schedules`
  (cron + ttl); deriving the displayed window from it keeps the UI truthful
  when an operator edits the schedule. Hardcode the window only as a
  fallback.

---

## The Documents System

A VS Code-style document model for apps that manage files or documents.
**Completely opt-in** — simple apps never need it.

`Documents` is an instantiable class: your app creates it, owns it, and
passes it where needed. The shell never sees it. Three concepts: a
**Document** (one per URI; holds content in memory, tracks dirty state), an
**Editor** (a view onto a document with its own viewport state; several can
view one document), and an **EditorGroup** (a pane holding an ordered list
of editors; groups split horizontally/vertically).

### Creating an instance

```typescript
constructor(vfs?: IVirtualFileSystem | null, workspace?: WorkspaceBinding)
```

- With no arguments, documents are static/in-memory (the scaffold's
  doc-tabs frame: `new Documents()` plus `openStaticDocument`).
- Pass an [`IVirtualFileSystem`](#the-virtual-file-system-ivirtualfilesystem)
  to open, save, and revert real files.
- Pass a `WorkspaceBinding` (`{ appState, updateAppState }` from
  `useWorkspace()`) to auto-persist the layout: open documents, groups, and
  splits restore on the next visit and debounce-save on every change.

A module-level holder is the standard pattern — your components can then
reach the same instance from anywhere in the tree:

```typescript
// src/docs.ts — shared instance for your app
import { Documents } from 'shell';
import type { IVirtualFileSystem } from 'shell';

let _docs: Documents | null = null;

export function getDocs(): Documents {
	if (!_docs) throw new Error('Documents not initialised');
	return _docs;
}
export function createDocs(vfs: IVirtualFileSystem): Documents {
	return (_docs = new Documents(vfs));
}
export function destroyDocs(): void {
	_docs?.destroy();
	_docs = null;
}
```

Create it once when the client is available (e.g. in a `useEffect` keyed on
`client`), calling `createDocs(vfs)` on mount and `destroyDocs()` on
cleanup — see the next section for the `vfs` object itself.

### Method reference

| Method | Description |
|---|---|
| `openDocument(uri, groupId?)` | Open a file (reads from the VFS if not open). |
| `openStaticDocument(uri, label, content?, groupId?)` | Open a read-only static document. |
| `createDocument(groupId?, content?)` | New untitled document; returns its URI. |
| `closeEditor(editorId)` | Close an editor (disposes the doc on last clean ref). |
| `updateContent(uri, content)` | Update in-memory content (marks dirty). |
| `saveDocument(uri)` | Write to the VFS (marks clean). |
| `revertDocument(uri)` | Re-read from the VFS. |
| `splitGroup(groupId, orientation)` | Split an editor group. |
| `splitGroupWithDocument(groupId, orientation)` | Split, moving the active document over. |
| `moveEditor(editorId, targetGroupId)` | Move an editor between groups. |
| `closeGroup(groupId)` | Close all editors in a group. |
| `updateSplitSizes(splitNodeId, sizes)` | Persist a split's pane sizes. |
| `setActiveEditor(groupId, index)` / `setActiveGroup(groupId)` | Activate an editor / focus a group. |
| `updateEditorViewState(editorId, viewState)` | Persist scroll/cursor state. |
| `getState()` / `getDocument(uri)` | Read without subscribing. |
| `useStore()` | React hook — re-renders on any state change. |
| `destroy()` | Clean up the instance. |

### React subscription

```typescript
const state = getDocs().useStore();
const group = state.groups[state.activeGroupId];
const editor = state.editors[group?.editorIds[group.activeEditorIndex] ?? ''];
const doc = editor ? state.documents[editor.documentUri] : undefined;
```

### Content type

`Document.content` is `unknown` — the exact value you store is the exact
value you get back. No serialization happens inside the class; the VFS
handles it at the storage boundary.

---

## The Virtual File System (IVirtualFileSystem)

The single abstraction for file I/O, created by your app and passed to
`new Documents(vfs)`:

```typescript
interface IVirtualFileSystem {
	list(dir: string): Promise<{ name: string; type: 'file' | 'dir' }[]>;
	read(path: string): Promise<unknown>;
	write(path: string, content: unknown): Promise<void>;
	rename(oldPath: string, newPath: string): Promise<void>;
	delete(path: string): Promise<void>;
	mkdir(path: string): Promise<void>;
}
```

Back it with whatever storage your app uses — the RocketRide client's
account store is the common case:

```typescript
const vfs: IVirtualFileSystem = {
	list: async (dir) => {
		const result = await client.fsListDir(`projects/${dir}`);
		return result.entries.map(e => ({ name: e.name, type: e.type }));
	},
	read:   (path) => client.fsReadJson(`projects/${path}`),
	write:  (path, content) => client.fsWriteJson(`projects/${path}`, content),
	rename: (o, n) => client.fsRename(`projects/${o}`, `projects/${n}`),
	delete: (path) => client.fsDelete(`projects/${path}`),
	mkdir:  (path) => client.fsMkdir(`projects/${path}`),
};
```

A REST-backed VFS works the same way — each method wraps a fetch.
`NOOP_VFS` (from `'shell'`) is the stand-in for a required VFS prop you do
not use.

---

## DocExplorer: File Tree Component

A generic file tree panel (like VS Code's Explorer): expand/collapse,
tree/flat toggle, selection and active highlight, inline rename/create,
context menus, status dots, optional child rows with action buttons,
keyboard navigation, drag-to-move, and OS drag-in upload.

The explorer is display-only over data you provide — you pass the `entries`
and handle actions in callbacks:

```tsx
import { DocExplorer, NOOP_VFS } from 'shell';
import type { DocExplorerConfig } from 'shell';

const config: DocExplorerConfig = {
	title: 'My Files',
	extensions: ['.txt', '.md'],   // null/omitted = show all
	displayName: (name) => name.replace(/\.(txt|md)$/, ''),
	emptyMessage: 'No files yet',
};

<DocExplorer
	vfs={NOOP_VFS}                 // required by contract, unused — pass NOOP_VFS
	config={config}
	entries={entries}              // you fetch and provide the flat entry list
	statuses={statusMap}
	isConnected={isConnected}
	activeFilePath={activeUri}
	onOpenFile={(path) => getDocs().openDocument(path)}
	onFileManage={(action, path, newName) => { /* 'rename' | 'delete' | 'createFolder' | 'createFile' */ }}
	onRefresh={() => refreshFileList()}
/>
```

Omitting `onFileManage` hides the file-management UI (display-only tree);
optional `onMove` / `onUpload` callbacks enable drag-to-move and
OS-drop upload.

---

## DocTabs and DocSplitLayout

`DocTabs` renders the tab bar for one editor group; `DocSplitLayout` renders
the whole split tree, calling you back once per leaf pane:

```tsx
import { DocSplitLayout, DocTabs } from 'shell';

<DocSplitLayout
	docs={docs}
	renderPane={(groupId) => (
		<>
			<DocTabs docs={docs} groupId={groupId} isActive />
			<MyEditorFor groupId={groupId} />
		</>
	)}
/>
```

`DocTabsProps`: `docs`, `groupId`, `isActive?` (focused-group styling),
`canClose?` (whether the group itself may close), `onDirtyClose?(editorId,
uri)` (intercept closing a dirty document to show a save prompt),
`onSplit?(groupId, orientation)`, `onCloseGroup?(groupId)`.

Tabs show a dirty-indicator dot and a close button on hover, and dispatch
`setActiveEditor`/`closeEditor` on the instance you pass.

---

## Cross-App Component Loading

Apps can expose UI components for other apps, and load UI components from
other apps at runtime.

**Exposing** — add entries to the descriptor's `components` catalog; they
bundle automatically because they are imported (no extra MF configuration):

```typescript
const descriptor: AppDescriptor = {
	id: 'acme.brandy',
	name: 'Brand Studio',
	branding: { appName: 'Brand Studio' },
	app: App,
	components: { BrandChart: BrandChartComponent },  // loadable by other apps
};
```

**Loading:**

```typescript
const Chart = useAppComponent('acme.brandy', 'BrandChart');
if (!Chart) return <div>Loading...</div>;
return <Chart data={myData} />;
```

The hook returns `null` while the target app's descriptor loads (triggering
the lazy load itself if needed), then the component. Cross-app loading is
the only sanctioned dependency between apps — never import another app's
source directly.

---

## Theming

The shell manages themes via CSS custom properties. Use `--rr-*` variables
for every color, font, and border — never hardcoded values. The user's
theme choice (light, dark, and other palettes, including a Visual
Studio-flavored one) swaps the values out from under you; an app built on
tokens needs no theme-specific code.

### Core tokens

| Variable | Purpose |
|---|---|
| `--rr-bg-default` / `--rr-bg-paper` | Main / card-panel backgrounds |
| `--rr-bg-panel` / `--rr-bg-card` | Floating panel (sheet, menu) / tile or card inside it |
| `--rr-bg-surface-alt` | Alternate (recessed) surface |
| `--rr-bg-widget` / `--rr-bg-input` | Widget-toolbar / input backgrounds |
| `--rr-bg-list-hover` / `--rr-bg-list-active` | List row hover/active |
| `--rr-text-primary` / `--rr-text-secondary` / `--rr-text-disabled` / `--rr-text-link` | Text colors |
| `--rr-brand` / `--rr-accent` / `--rr-accent-faded` | Brand and accent colors |
| `--rr-border` / `-hover` / `-focus` / `-input` | Border colors |
| `--rr-color-success` / `-warning` / `-error` / `-info` | Semantic status colors |
| `--rr-scm-added` / `-modified` / `-deleted` | Source-control change colors (file decorations, diff lines) |
| `--rr-font-family`, `--rr-font-size` / `-sm` / `-xs` | Primary font and sizes |
| `--rr-icon-color` | Default icon tint |
| `--rr-chart-blue` … `--rr-chart-red` | Categorical chart palette (blue, green, yellow, purple, orange, red) |
| `--rr-chart-1` … `--rr-chart-20` | Numbered series for charts with many categories; series index n takes `--rr-chart-(n mod 20 + 1)` |

There is no monospace token — use a fallback stack:
`fontFamily: 'var(--rr-font-mono, Consolas, monospace)'`.

The full token map type is exported as `ThemeTokens` from `'shell'`.

### Responding to theme changes

Styles built on `var(--rr-*)` update automatically. If you draw to a canvas
or otherwise need the raw values:

```typescript
useShellEvent('shell:themeChange', ({ tokens }) => {
	redraw(tokens['--rr-brand']);
});
```

Test both palettes with the Design tab's theme preview toggle before you
deploy.

---

## Styles Doctrine

The platform's UI conventions — the App Builder's Components gallery shows
all of it live.

1. **Plain CSS via style objects.** No CSS frameworks, no MUI, no
   styled-components, no separate stylesheet files. Each component file
   declares one named `styles` const at the top:

   ```typescript
   const styles: Record<string, React.CSSProperties> = {
   	wrap: { padding: 40, fontFamily: 'var(--rr-font-family, system-ui)' },
   	title: { fontSize: 22, fontWeight: 600, color: 'var(--rr-text-primary)' },
   	sub: { marginTop: 8, fontSize: 13, color: 'var(--rr-text-secondary)' },
   };
   ```

   JSX references `styles.wrap` — no inline object literals scattered
   through the markup.

2. **Tokens for every visual value.** Colors, fonts, and borders always come
   from `--rr-*` variables so all themes work for free.

3. **Stock components first.** Before building a card, badge, modal, grid,
   or input from scratch, check the surface: `Button`, `Card`, `Modal`,
   `ConfirmDialog`, `StatusBadge`, `Banner`, `InputField`, `ToggleGroup`,
   `Chip`, `DataGrid`, `TabControl`, `TabPanel`, `EmptyState`, `Section`,
   `DetailPanel`, `SidebarMenu`, `ChatView`, and more — all importable from
   `'shell'`, all token-styled and theme-correct.

4. **`commonStyles` for shared shapes.** `'shell'` exports a curated style
   vocabulary — `card`/`cardHeader`/`cardBody`, the `button*` family,
   `modal*`, `listRow`, `badge`, `tableHeader`/`tableCell`, `textMuted`,
   `fontMono`, `labelUppercase`, the `indicator*` status dots, and layout
   helpers (`columnFill`, `headerBar`, `tabContent`). Spread and extend
   (`{ ...commonStyles.buttonPrimary, minWidth: 96 }`) for genuinely
   shared shapes; keep one-off styling in your own `styles` const.

5. **No emojis** in UI text or output. Use the icon set (`Bx*` components
   from `'shell'`) for glyphs.

---

## Build Configuration

The scaffolded `rsbuild.config.mts` is the canonical build. Every setting
exists for a reason — change your ports and entries freely, but keep the
Module Federation shape intact:

```typescript
import fs from 'node:fs';
import path from 'node:path';
import { defineConfig } from '@rsbuild/core';
import { pluginReact } from '@rsbuild/plugin-react';
import { pluginModuleFederation } from '@module-federation/rsbuild-plugin';

// The container is named <developerId>_<slug>: the App Builder passes your
// organization's developer id as RR_DEVELOPER_ID; without one the reserved
// local namespace applies (local_<slug>). A deployed build is named by the
// server from the registry row, never by this file.
const pkg = JSON.parse(fs.readFileSync(path.resolve(__dirname, 'package.json'), 'utf-8'));
const appSlug = String(pkg.appManifest?.id ?? 'unknown').split('.').pop();
const moduleId = `${process.env.RR_DEVELOPER_ID || 'local'}.${appSlug}`.replace(/[^a-zA-Z0-9_$]/g, '_');

export default defineConfig(() => ({
	plugins: [
		pluginReact(),
		pluginModuleFederation({
			name: moduleId,
			filename: 'remoteEntry.js',
			exposes: { './AppDescriptor': './src/AppDescriptor.ts' },
			dts: false,
			runtime: false,               // host provides the MF runtime
			shareStrategy: 'loaded-first', // use the host's loaded singletons
			shared: {
				react: { singleton: true, eager: true, requiredVersion: '^18.2.0' },
				'react-dom': { singleton: true, eager: true, requiredVersion: '^18.2.0' },
				// Platform modules arrive from the host's share scope at
				// runtime, never bundled; types come from the vendored shell.tgz.
				'shell': { singleton: true, requiredVersion: false, import: false },
				'rocketride': { singleton: true, requiredVersion: false, import: false },
			},
		}),
	],
	// .pipe files are JSON — importable and passable to client.use().
	tools: {
		rspack: {
			// A failed build emits nothing — the preview keeps the last good one.
			optimization: { emitOnErrors: false },
			module: { rules: [{ test: /\.pipe$/, type: 'json' } as const] },
		},
	},
	server: { port: 3101, cors: { origin: '*' } },
	dev: { hmr: true, lazyCompilation: false, client: { protocol: 'ws', host: 'localhost', port: '<port>' } as const },
	source: { entry: { index: './src/index.ts' } },
	output: { assetPrefix: 'auto' },
}));
```

Key rules:

- **One expose.** `./AppDescriptor` is the only MF entry; everything it
  references (including the cross-app `components` catalog) bundles
  automatically.
- **The async boundary is mandatory.** `src/index.ts` must stay
  `import('./AppDescriptor');` so shared-module negotiation happens before
  any of your code runs.
- **Keep the shared block as scaffolded.** `react`/`react-dom` are eager
  singletons; `shell`/`rocketride` are host-provided (`import: false`).
  Bundling your own copy of any of them breaks the app at load time.
- **Keep the exact MF plugin pin** (`2.5.1`) — see
  [the scaffold table](#the-scaffolded-files).
- **Keep `emitOnErrors: false`.** A failed build then emits nothing, and the
  preview keeps running the last good build until the fix lands. Without
  it, the failed build's hot update disposes every module only the broken
  file imported, and every later save silently fails to apply. Apps
  scaffolded before this setting existed should add it under
  `tools.rspack`.
- **`npm run build` = `tsc --noEmit && rsbuild build`.** Type errors fail
  the local build exactly as the server build will (unless waived with
  `typecheck: false`).

You normally never run these yourself — the watch runs the dev server, and
deploys build on the server — but they are there for CI or scripted checks.

**The `dist/` folder is never served.** `npm run build` writes `dist/` in
your app folder, and nothing reads it: not the preview, not the server. A
local build only proves that the app compiles. The two places a browser
gets your app from are:

- **The preview** loads it from the watch's dev server (see
  [The Dev Loop](#the-dev-loop)). If a change does not appear there, read
  the watch status line. Rebuilding into `dist/` will not help.
- **Everyone else** loads a deployed version, which the server built itself
  from your uploaded source and serves at
  `/apps/<developerId>.<slug>/v<N>/remoteEntry.js` (see
  [Deploy and Publish](#deploy-and-publish)). If a change does not appear
  for them, deploy a new version and publish it.

The served path is keyed on the registry name, the deploying
organization's developer id plus the manifest's slug, never on the name of
your app folder.

---

## Deploy and Publish

The Deploy tab is the shipping console. Its model, in one sentence:
**deploy** creates immutable versions on the server; **publish** points
audiences at them.

### Register as a developer (once per organization)

If your org has no developer id yet, RocketRide and the VS Code
extension's tool views show the developer-id page in place of their content
while connected to RocketRide Cloud (Settings, sign-out and organization
switching stay available; offline use is not gated): an org admin claims a
slug there (letters and underscores, e.g. `acme_labs`), and a member is
told an org admin must, with the admins' names when the member list can be
read. Every app
you deploy is registered as `<developerId>.<slug>` — the namespace
guarantee: the name comes from your organization at deploy time, so nobody
outside your org can ever deploy into it, and nothing in a file can claim
another org's namespace.

Registering is an org admin's step, happens once, and is permanent: the
slug is the org's publisher identity, a different one later is refused, and
`local` is reserved. It
exists on RocketRide Cloud only; a self-hosted server publishes under the
fixed `rocketride` namespace. Without the App Builder, the npm CLI's
`rocketride app developer status` shows whether it is done and `rocketride
app developer register <id>` claims it (both use the deployment target,
`ROCKETRIDE_DEPLOY_*`; the Python CLI does not have the `app developer`
verbs yet, so use the SDK calls); in code, `client.developerStatus()` and
`client.registerDeveloper(id)` (Python: `developer_status()` and
`register_developer(id)`). Deploying from an org with no developer id fails
with "requires a registered developer id" and names the same ways.

### Deploy — the "+ Deploy" card

Clicking **Deploy** ("snapshot the current build to the server") asks for
an optional "what changed" comment, then packs your app's **source** into a
zip mirroring the workspace tree (app folder plus `appManifest.include`
extras, `.gitignore`-filtered, 50 MB zipped cap) and uploads it. The server
owns the build — it installs dependencies, type-checks (unless
`typecheck: false`), and builds; client-produced binaries are never
trusted. The result is the next **registry version**: an immutable integer
(`v7`), the version's wire identity forever. Your `package.json` semver
rides along as a display pill only (it may repeat across deploys; the
registry int never does).

**Replace the scaffold README before the first deploy.** The pack ships it
and the store listing renders it verbatim — boilerplate on v1 costs a
deploy + republish cycle to fix, because versions are immutable.

While the server works, the version card shows a live build ticker
(`uploaded`, `installing`, `checking`, `building`, ...). On success it
clears; on failure the card gets a **failed** badge that is a door — click
it to open the full phase-by-phase build log, failure reason at the end.
The Review tab's timeline opens the same log with **View build log**. An
app whose builds have all failed is missing from the shell, so opening it
shows your organization a screen that names
`rocketride deploy log <appId> <version>` instead of "App not found".

A fresh deployment is born **private**: it exists in your org's registry,
can be published internally, and is invisible to everyone else.

### Publish — "Publish to..."

Each servable version card offers **Publish to...** with one row per
audience:

| Rung | Handle | Who gets it |
|---|---|---|
| Personal | `@me` | Your own desktop — lands there automatically. |
| Team | `@<team>` (by name, any case) or `=team/<tid>` | Members of that team. |
| Public | `@public` | The store — only versions approved by review. |

Choosing a row **is** the action: the audience's pointer moves to that
version. First publish, update, promote, and rollback are all this one
pointer move — to roll back, publish the older version to the same rung
("repoint, never rebuild"). Internal rungs serve instantly; `@public`
requires review. There is no separate org rung — "org-wide" is a team your
org admin maintains. **Remove** on a where-live row is soft: the audience
stops being served, but versions and audit history survive; publishing to
that audience again revives it.

### The review ladder (public store only)

- **Submit for review** appears on the newest servable private version
  (review always tracks your current work — to ship older code, deploy it
  again as a new version). Submitting flips the version `private → submit`.
- **Withdraw** cancels your own submission (`submit → private`).
- Reviewers reject a submission whose bundled `.pipe` files reference a
  node outside the catalog (see 'Catalog nodes only' under Embedding
  Pipelines). No preflight checks this for you: read the providers in your
  `.pipe` files before you submit.
- The verdict lands as `ready` (approved — publishable to `@public`) or
  `rejected`, pushed live to your App Builder (`app:statusChanged`), with
  reviewer notes on rejection.
- The whole exchange — submissions, verdicts, and free-form messages both
  ways — lives on the Package tab's **Review** side tab. You can message the
  review team there at any time, including before submitting.

### Where this app is live

The reverse index below the rail: one row per rung showing the pinned
version, its state (`enabled` / `approved` / `in review`), the audience
("on your desktop", "3 testers", "listed"), and when it was deployed there.

### Taking an app down: disable vs remove

Both verbs act on ONE audience binding — the rung's pointer — and both stop
that audience's serving immediately. Neither touches registry versions,
other rungs, or the app's history: there is no hard delete anywhere in the
deploy model.

| | **Disable** | **Remove** |
|---|---|---|
| Serving | Stops — a disabled binding never serves. | Stops. |
| Where-live listing | The row STAYS, marked disabled — a visible off switch. | The row disappears from listings. |
| Versions & history | Untouched; the action lands in the deployment history. | Untouched — soft-remove: versions and audit history survive. |
| Coming back | Publish any version to the rung — publishing always re-enables the binding. | Publish to that audience again; the binding revives. |

What users on the audience see: the app drops out of their catalog at the
next manifest refresh (login or account rebuild) — no error, it is simply
no longer offered. The gate is real, not cosmetic: a disabled or removed
binding also stops *entitling* anyone to load that version's bundle, so a
pulled version cannot be resurrected by a stale link.

Choosing: **disable** is the pause you intend to reverse — an incident, a
version you want off the air while you investigate — and the still-visible
row is the reminder. **Remove** is the statement that you no longer serve
this audience at all, and it tidies the table. The Deploy tab's **Remove**
action on a where-live row is the remove verb; from scripts,
`client.removeAppPublish(appId, target)` performs remove and
`client.disableAppPublish(appId, target)` performs disable. For the `@public` row,
only the developer organization may do either.

### Testing a specific published version: the version override

Every registry version stays loadable forever, so testing an older (or a
not-yet-published) version never means republishing. Two ways in:

- **The version drop list** on the app's desktop tile — pick any version
  you are entitled to.
- **A deep link**: `?appid=<your.app>&version=<registry int>` (e.g.
  `?appid=acme.brandy&version=7`) — the registry version integer is the
  version's wire identity, and it is the only form the shell accepts. The
  `package.json` semver is display only; a non-integer value (`1.3.0`,
  `7abc`) is rejected outright rather than partially parsed, and the page
  falls back to normal resolution.

Both create a **session override**: it lives in the browser tab and dies
with it — deliberately never persisted server-side, so an override cannot
sit forgotten and quietly serve old code weeks later. Within the tab, the
resolution order is: your local dev registration first (while a watch or
preview is serving the app, it owns the container outright), then URL
`?version=`, then the session override, then the server's default for your
rungs.

Mechanics worth knowing:

- **One version per page.** A loaded app is committed to its version for
  the life of the document — picking a different version after the app has
  loaded reloads the page once (before it loads, the switch is instant).
- **The dev build wins.** While your watch is serving the app, the local
  dev registration (the preview page registers your dev bundle client-side)
  takes precedence over any override — stop the dev session to test served
  versions.
- **Entitlement is enforced per request.** You can load any version served
  on a rung visible to you (your `@me`, a team you belong to, the approved
  store version) — or any version you deployed yourself, published or not.
  That last rule is what makes the override the pre-publish smoke test:
  deploy, deep-link the new version, verify, then publish.
- **Going back**: pick the default entry in the drop list (one reload
  restores normal resolution), or just close the tab — the override dies
  with it.

### Automation

Everything the Deploy tab does is scriptable — the UI and the SDKs call the
same verbs (TypeScript camelCase / Python snake_case):

| Action | TypeScript verb | CLI |
|---|---|---|
| Live preview (dev loop) | `rocketride/app-dev` (`DevSession`, `devPreviewUrl`) | `rocketride app dev [app] --open` |
| List versions | `client.listDeployments(appId)` | `rocketride app versions [app]` |
| Deploy the app's source | `client.deploy.addApp(appFolder, { comment })` | `rocketride app deploy [app]` |
| Wait for the server build | `client.waitForAppBuild(appId, version)` | (built into `app publish` / `app deploy --publish`) |
| Publish to a rung | `client.publishApp(appId, version, target)` | `rocketride app publish [app] [version] --to <target>` |
| Remove a binding | `client.removeAppPublish(appId, target)` | `rocketride app unpublish [app] --from <target>` |
| Disable a binding | `client.disableAppPublish(appId, target)` | `rocketride app disable [app] --from <target>` |
| Where live | `client.whereApp(appId)` | `rocketride app where [app]` |
| Submit / withdraw review | `client.submitApp(...)` / `client.withdrawApp(...)` | `rocketride app submit|withdraw [app] [version]` |
| Review thread reply | `client.replyApp(appId, message)` | `rocketride app reply [app] -m <text>` |
| Build log | `client.buildLog(appId, version)` | `rocketride app log [app] [version]` |

The Python client mirrors every verb (`publish_app`, `submit_app`,
`where_app`, ...). See `ROCKETRIDE_typescript_API.md` and
`ROCKETRIDE_python_API.md` for client setup and the full reference.

---

## Reference: Complete API Surface

Everything importable from `'shell'`. (SDK types — payloads, results,
configs — are also re-exported type-only from `'shell'`, so
`import type { ConnectResult } from 'shell'` works everywhere.)

### Hooks

`useShellConnection()`, `useClient()`, `useConnectionStatus()`,
`useShellApiConfig()`, `useAuthUser()`, `useLogout()`,
`useSubscriptions()`, `useWorkspace()`, `usePrefs()`, `useShellEvent()`,
`useAppComponent()`, `usePolling()`, `useDebouncedValue()`,
`useAnnouncements()`, `useClickOutside()`, `useFixedPopupPosition()`,
`useSidebarCollapsed()`, `useIframeBridge()`

### Client access & events

`getClient()`, `ConnectionManager` (singleton class:
`getInstance()`, `on()`, `emit()`, `onAny()`, `getDebugLog()`,
`clearDebugLog()`, `isConnected()`, `getAccountInfo()`,
`getCachedServices()`, `refreshServices()`), `ConnectionState`

### Layout & documents

`AppLayout`, `Documents` (class), `DocTabs`, `DocSplitLayout`,
`DocExplorer`, `NOOP_VFS`, `Explorer`

### Stock UI components

`Button`, `StatusBadge`, `StatusDot`, `EmptyState`, `Banner`, `InputField`,
`ToggleGroup`, `Chip`, `ChipAdd`, `DropZone`, `Card`, `MiniCard`,
`MiniContainer`, `Section`, `LabelValue`, `ContentHeader`, `RocketRideMark`,
`DetailPanel`, `PanelTabBody`, `TabControl`, `TabPanel`, `Modal`,
`SaveFileDialog`, `ConfirmDialog`, `PopupRow`, `SidebarMenu`,
`SidebarFooter`, `SidebarCollapsedProvider`, `SidebarCollapsedGate`,
`DataGrid`, `CardDataGrid`, `FilterStrip` (+ grid helpers
`createActionsColumn`, `autoFormatter`, `badgeEl`, `buttonEl`, `avatarEl`,
`monoEl`, `mutedEl`, `matchesSearch`, `formatDateValue`), `ChatView`,
`MessageList`, `MarkdownRenderer`, `useChatMessages`, `ConnectionCard`,
`ConnectionCardAdd`, `ConnectionManagerView`, `AccountView`,
`CheckoutModal`, `PlanPicker`, `UpgradeModal`

### Styling, formatting, icons

`commonStyles`, `applyTheme`, `formatBytes`, `formatDate`, `formatDuration`,
`formatNumber`, `formatTime`, `formatUptime`, `formatTimeAgo`,
`formatDayTime`, `isInVSCode`, and the full `Bx*` icon set (`BxPlus`,
`BxTrash`, `BxCog`, `BxPlay`, ...) — browse them all in the App Builder's
Components gallery.

### Key types

`AppDescriptor`, `AppLayoutProps`, `ShellAppProps`, `AppManifestEntry`,
`ShellBrandingConfig`, `IWorkspaceContext`, `WorkspacePrefs`,
`WorkspaceState`, `AppWorkspaceState`, `SettingValue`, `SettingSchema`,
`AppConfiguration`, `IPrefsApi`, `ShellEventMap`, `ConnectionStatus`,
`DebugLogEntry`, `AuthUser`, `RocketRideClient`, the Documents model types
(`Document`, `Editor`, `EditorGroup`, `SplitOrientation`, `DocumentsState`,
`WorkspaceBinding`, `LayoutNode`), `IVirtualFileSystem`,
`DocExplorerProps`, `DocExplorerConfig`, `DocEntry`, `DocEntryStatus`,
`DocTabsProps`, `DocSplitLayoutProps`, `ThemeTokens`

---

## See Also

`ROCKETRIDE_CONCEPTS.md` (the shared platform model — lifecycle,
connection, the app/pipeline seams), `ROCKETRIDE_PIPELINES.md` (authoring
`.pipe` content, patterns, pitfalls), `ROCKETRIDE_COMPONENT_REFERENCE.md`
(every pipeline component), `ROCKETRIDE_typescript_API.md` /
`ROCKETRIDE_python_API.md` (the client SDKs — see §Apps for the
deploy/publish automation verbs), `ROCKETRIDE_OBSERVABILITY.md` (runtime
logs, lifecycle events, traces).
