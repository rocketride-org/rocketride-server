---
title: Set Up Claude
sidebar_label: Claude
sidebar_position: 1.5
description: Add RocketRide to claude.ai, Claude Desktop and Claude Code, turn it on for a Team or Enterprise organization, and fix sign-in problems.
---

# Set Up Claude

RocketRide connects to claude.ai, Claude Desktop and Claude Code through one
URL:

```text
https://api.rocketride.ai/mcp
```

Each person signs in with their own RocketRide account the first time Claude
connects. The sign-in page also lets you create an account.

On a Team or Enterprise plan, an owner starts with the next section, and
members go to [Connect as a member](#connect-as-a-member). On your own plan, go
to [Add RocketRide for yourself](#add-rocketride-for-yourself). In a terminal,
go to [Claude Code](#claude-code).

## Add RocketRide to an organization

On Team and Enterprise plans, an Owner or Primary Owner adds RocketRide once
for the whole organization. On Enterprise, anyone whose custom role includes
**Manage access to Libraries** can too. Owners can also make tools that change
things need approval, or block them. See
[What Claude asks before it runs a tool](#what-claude-asks-before-it-runs-a-tool).

1. Open **Organization settings > Connectors**.
2. Click **Browse connectors** at the bottom of the page. If RocketRide is
   listed, select it, click **Add to your team**, and skip to
   [Connect as a member](#connect-as-a-member).
3. If it is not listed, close the directory, then click **Add** and **Custom >
   Web**. Name it `RocketRide` and enter the URL above. If the dialog shows
   **Continue**, click it.
4. Under **Authentication**, choose **Sign in now** or **Sign in when needed**.
   Either works. Do not choose **No sign-in**.
5. Under **OAuth client**, choose **Register automatically**. Claude marks
   **Use Claude's published identity** as recommended, but RocketRide's sign-in
   uses **Register automatically**. If the dialog shows everything on one
   screen, **OAuth client** is under **Advanced**.
6. Leave **Request headers** empty, if the dialog has it, and click **Add**.

### Connect as a member

Adding RocketRide to the organization does not give anyone access. Each member
connects their own account:

1. Open **Customize > Connectors** and find RocketRide. A custom connector has
   a **Custom** label.
2. Click **Connect** and sign in to RocketRide in the browser window.

## Add RocketRide for yourself

On Free, Pro, Max and Ultra plans:

1. Open **Customize > Connectors**.
2. Click **+** next to **Connectors** to browse the directory. If RocketRide is
   listed, select it, click **Connect** or **Install**, and skip to step 6.
3. If it is not listed, close the directory. Back in **Customize >
   Connectors**, click **+ Add** and choose **Add custom connector**. If the
   menu shows **Custom** instead, choose **Custom > Web**. Name it
   `RocketRide`, enter the URL above, and click **Continue** if the dialog
   shows it.
4. Under **Authentication**, choose a sign-in option, not **No sign-in**.
5. Under **OAuth client**, choose **Register automatically**, not the
   recommended **Use Claude's published identity**. On a one-screen dialog,
   **OAuth client** is under **Advanced**. Leave **Request headers** empty, if
   the dialog has it, and click **Add**.
6. Sign in to RocketRide in the browser window that opens. If no window opens,
   click **Connect** next to RocketRide.

A Free plan allows one custom connector. Anthropic's guides have the current
menus:
[adding a connector by URL](https://claude.com/docs/connectors/custom/add-unlisted),
[custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
and [the connectors directory](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities).

## Check that it works

In a chat, open the **+** menu, then **Connectors**, and turn RocketRide on.
If RocketRide is not in that list, connect it in **Customize > Connectors**.
Then ask "Which RocketRide components can I use?" Claude should call `search`,
then `execute_read` with the `list_components` function, and list them.

## Claude Code

If you added RocketRide in claude.ai and Claude Code is signed in with the same
claude.ai account, it is already there. Run `/mcp` and look for RocketRide in
the claude.ai list. In an organization, use that one, so your owner's tool
settings apply. A RocketRide server you added in Claude Code earlier hides that
connector: find its name with `claude mcp list` and run
`claude mcp remove <name>` in each project where you added it. If it is in more
than one scope, remove each one with `--scope local`, `--scope project` or
`--scope user`.

Only if you cannot use a claude.ai connector, add it in Claude Code:

```bash
claude mcp add --transport http rocketride --scope user \
  https://api.rocketride.ai/mcp
```

Then run `/mcp`, pick `rocketride`, and finish the sign-in in your browser.
From a shell, `claude mcp login rocketride` does the same. With
`--scope user`, RocketRide works in every project. If you also have the
claude.ai connector, Claude Code uses the server you added here and hides the
connector.

To check, ask "Which RocketRide components can I use?"

Under tool search, Claude Code loads all five RocketRide tools at the start, as
the server asks.

## What Claude asks before it runs a tool

RocketRide has five tools, and each one tells Claude whether it only reads or
also makes changes:

- **`search`** and **`execute_read`** only read: they find functions and pipes,
  and look up components, runs, logs, files in your RocketRide store,
  deployments and your account. `execute_read` also runs published pipes whose
  nodes only read, and those runs spend credits.
- **`execute_write`** and **`upload_file`** make changes: they start, feed and
  stop runs, save files and templates, deploy and schedule pipelines, and save
  uploaded files.
- **`execute_destructive`** deletes things or does what can't be undone, such
  as deleting files or deployments and running raw database statements.

Claude asks for your approval before it runs a tool that makes changes, unless
you or an owner chose to always allow it. It may also ask before a read-only
tool.

RocketRide can also ask you itself, before every `execute_destructive` call
and before any change that reaches your whole organization (`@org`) or everyone
(`@public`). That question appears only in Claude apps that support MCP's
round-trip questions. Where Claude can't show it, the call runs if your account
allows it, and Claude's own approval is the only check. So keep
`execute_destructive` on **Needs approval**, and don't choose **Allow always**
for it.

**Owners** set this per tool for the whole organization. In **Organization
settings > Connectors**, select RocketRide, open its **Tools** tab, and pick
**Always allow**, **Needs approval** or **Blocked**. If the **Tools** tab is
empty, connect RocketRide to your own account first in **Customize >
Connectors**.

**On your own plan**, the approval prompt offers **Allow always**. Use it only
for tools you are happy to run without asking.

The [annotations table](/connect/mcp/http/tools#annotations) lists every tool
and why it is marked the way it is.

## Fix sign-in problems

**Claude shows an authentication error the first time.** That is expected.
The server answers `401` until you sign in. Click **Connect** and finish the
sign-in in the browser window.

**Claude says it has no RocketRide tools.** RocketRide is off in this chat.
Open the **+** menu, then **Connectors**, and turn RocketRide on.

**The sign-in window closed or showed an error.** Click **Connect** again. If
it still fails, remove RocketRide and add it again, then sign in. In an
organization, an owner removes and adds it in **Organization settings >
Connectors**.

**RocketRide tools stopped working after a while.** Your sign-in may have
expired. In **Customize > Connectors**, disconnect RocketRide and connect it
again.

**A member cannot find RocketRide.** An owner has to add it to the organization
first. See [Add RocketRide to an organization](#add-rocketride-to-an-organization),
then [Connect as a member](#connect-as-a-member).
If RocketRide is in the connectors directory, a member can also click
**Request** on its page, if the organization allows requests.

**Claude cannot reach a self-hosted engine.** claude.ai and Claude Desktop
connect from Anthropic's servers, not from your computer. Your engine's URL
must be reachable from the internet over HTTPS on port 443
([Anthropic's network requirements](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)).
Claude Code connects from your own machine, so it can use a local engine. See
[Self-hosting](/connect/mcp/http/self-hosting).

Still stuck? Ask in [Discord](https://discord.gg/PMXrtenMsY).

## Files and the dropper

To give RocketRide a file, ask Claude to upload it to your store. Claude calls
`upload_file` with a path:

- In claude.ai and Claude Desktop, the file dropper appears in the chat. Drop
  the file there.
- In Claude Code, Claude runs the `curl` command from the result on your
  machine, or gives it to you.

The link in the result works once, for one hour, for files of up to 500 MB.
Then ask Claude to run a pipe on the file. It passes the file's path in your
store. See [Resources & Widgets](/connect/mcp/http/resources-and-widgets#the-file-dropper).

## Limits

- **Time.** Claude waits up to 240 seconds for one tool call on claude.ai and
  Claude Desktop. RocketRide answers a pipe run within 45 seconds. If the run is
  still going, the answer says "running", and Claude checks on it with
  `monitor` and reads the output from your store. In Claude Code,
  `MCP_TOOL_TIMEOUT` sets the wait.
- **Size.** RocketRide cuts any result over 40,000 characters and says how to
  get the rest. Claude Code also limits a result to 25,000 tokens unless you
  raise `MAX_MCP_OUTPUT_TOKENS`, so ask for one trace or one page of a log
  rather than a whole run.

These limits are Anthropic's
([limits for connectors](https://claude.com/docs/connectors/building#design-within-the-size-and-timeout-limits)),
apart from RocketRide's own 45 seconds and 40,000 characters.
