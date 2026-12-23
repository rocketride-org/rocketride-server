# Playground

One front end for every agent. Open an agent, then talk to it: ask it questions, drop files on it, and see what comes back, drawn by what each answer is. Every agent you open is a **recent agent**, and each one keeps its **conversations**.

One package, two ways in:

- **In the browser**: a signed-in deep link, `?appid=rocketride.playground&pipe=<address>`, or an agent tile on the desktop or in the Catalog, opens the agent. With no `pipe=`, it opens the agent you used last, in a New conversation; the agent picker is the page only until you have opened one, and a tile's Open opens that agent.
- **As a dev tool** in RocketRide and VS Code: the recent agents list sits in the tool sidebar, and each agent opens as its own tab. A request source's **Open in Playground** on the canvas opens it beside the canvas, and starts the pipeline first when it is stopped.

Either way, the search at the top of the sidebar ("Open an agent…") opens another agent: your running Play runs (Advanced), your agents and, as you type, the store. ↑ ↓ move, Enter opens, Esc gives the tree back. Every open puts the cursor in the bar.

---

## What it does

- **Recent agents and conversations.** The sidebar is a tree: each agent you have opened, and under it its conversations, newest first. They are kept in your own file store through the shared agent session store (`.agents/rocketride.playground/`), so they are the same in the browser, RocketRide and VS Code. A question is kept from the moment it is sent: if the page closes before the answer, the conversation shows the request as interrupted, with **Send again**, once the page has been gone for two minutes. Until then, and in a second tab while the first one waits, it shows as running, and the answer appears when it comes. A request that fails, as when the connection drops, says why. What looks like a key or a password is stored as `[redacted]`, in your questions and in the answers.
- **The bottom bar follows the agent.** An agent that reads questions gets the chat input; one that reads files gets a drop bar; one that reads both gets the chat input with an attach button.
- **Answers in the conversation.** Your files upload with their progress in your bubble; the agent's bubble shows what it is doing while it works, then the results: a field table, text, documents, a gallery, or a table, with tabs when an answer carries several kinds.
- **Agents that work on their own.** An agent whose source listens or scans takes nothing here; the Playground says so and offers what you can do instead. Nothing is ever sent to it.
- **Simple and Advanced.** Simple shows plain answers with friendly field names; Advanced shows keys as returned, Raw, and where the call answered.

## Addresses

`developerId.pipelineId` is the agent; `developerId.pipelineId.source` names one of its sources.

## Development

```bash
./builder playground-ui:build   # bundle + register in apps.json + copy to dist
./builder playground-ui:dev     # rsbuild dev server
./builder playground-ui:test    # node:test over tests/
```

Platform guide for apps: `.rocketride/docs/ROCKETRIDE_APPS.md`.
