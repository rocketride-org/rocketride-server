// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// PIPELINES TOOL — the introduction page CONTENT (ships with the tool)
// =============================================================================
//
// A complete standalone HTML document (own styles, no external fetches),
// rendered by the hosts' generic intro viewer. Host-safe: plain strings,
// importable by the VS Code extension host.
// =============================================================================

import { introHeader } from '../introHeader';
import { INTRO_STYLE } from '../introStyle';

/** Tab / panel title. */
export const INTRO_TITLE = 'Introduction to Pipelines';

/** The complete standalone HTML document. */
export const INTRO_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Introduction to Pipelines</title>
<style>${INTRO_STYLE}</style>
</head>
<body>

${introHeader('pipelines', 'Pipelines', 'A pipeline is a graph of nodes that runs on the RocketRide server. You wire it on the canvas or in a <code>.pipe</code> file, run it, then publish it so people, apps and scripts can call it.')}

<div class="wrap">

  <h2>What a pipeline is</h2>
  <p>
    Data enters at a <strong>source</strong> node (Chat, Webhook, Dropper,
    Telegram Bot), passes through nodes that parse, embed, search or ask a
    model, and ends at a response node that returns the result to the caller.
    A pipeline that only loads data can end at a store.
  </p>
  <p>
    Nodes connect in two ways. <strong>Lanes</strong> carry data from one node
    to the next. <strong>Control connections</strong> attach a node that
    another node calls, such as the LLM, memory and tools of an agent.
  </p>

  <div class="diagram">
    <div class="ctrl">
      <div class="flow">
        <div class="node"><div class="t">Chat</div><div class="s">source</div></div>
        <div class="arrow">&#8594;<span class="lane">questions</span></div>
        <div class="node alt"><div class="t">Agent</div><div class="s">calls the nodes below</div></div>
        <div class="arrow">&#8594;<span class="lane">answers</span></div>
        <div class="node"><div class="t">Return Answers</div><div class="s">response</div></div>
      </div>
      <div class="stem"></div>
      <div class="row">
        <div class="node alt"><div class="t">LLM</div><div class="s">control</div></div>
        <div class="node alt"><div class="t">Memory</div><div class="s">control</div></div>
        <div class="node alt"><div class="t">HTTP Request</div><div class="s">control, a tool</div></div>
      </div>
    </div>
  </div>

  <p>
    The whole pipeline is one JSON file,
    <code>pipelines/&lt;id&gt;/&lt;id&gt;.pipe</code>. The canvas reads and
    writes that file, so you can edit either one.
  </p>

  <h2>Lanes</h2>
  <p>
    A lane has a type, and two nodes connect only when one produces the lane
    the other accepts.
  </p>
  <div class="table-scroll">
  <table>
    <tr><th>Lane</th><th>Carries</th></tr>
    <tr><td><code>tags</code></td><td>A file as it arrives from a source</td></tr>
    <tr><td><code>text</code>, <code>table</code></td><td>Plain text and tabular data</td></tr>
    <tr><td><code>documents</code></td><td>Chunks ready to embed and store</td></tr>
    <tr><td><code>questions</code>, <code>answers</code></td><td>What goes to a model or agent, and what comes back</td></tr>
    <tr><td><code>image</code>, <code>audio</code>, <code>video</code>, <code>json</code></td><td>Media and JSON payloads</td></tr>
  </table>
  </div>
  <p>
    When two lanes do not match, put a node between them that converts one to
    the other. Parser turns <code>tags</code> into <code>text</code>,
    <code>table</code> and media lanes. Question turns <code>text</code> into
    <code>questions</code>. An LLM node turns <code>questions</code> into
    <code>answers</code>.
  </p>

  <h2>Control connections and agents</h2>
  <p>
    A control connection carries no data. It says which node another node may
    call. Each node type declares what it needs, and validation checks it.
  </p>
  <div class="table-scroll">
  <table>
    <tr><th>Agent node</th><th>LLM</th><th>Memory</th><th>Tools</th></tr>
    <tr><td><code>agent_rocketride</code></td><td>exactly one</td><td>exactly one, such as <code>memory_internal</code></td><td>any number</td></tr>
    <tr><td><code>agent_crewai</code>, <code>agent_langchain</code>, <code>agent_llamaindex</code>, <code>agent_deepagent</code></td><td>at least one</td><td>none, they have no memory port</td><td>any number</td></tr>
  </table>
  </div>
  <ul>
    <li>An agent can be a tool of another agent. The parent calls it as <code>&lt;node id&gt;.run_agent</code>.</li>
    <li><code>tool_pipe</code> turns a branch of the same pipeline into one tool. <code>mcp_client</code> adds the tools of an MCP server.</li>
    <li>Agents are not the only nodes that call an LLM. The database and graph nodes use one to write SQL or Cypher from a question.</li>
  </ul>

  <h2>Keys and settings</h2>
  <p>
    A <code>.pipe</code> file holds no keys. A node that reaches an outside
    service names a <strong>connection</strong>, and the connection holds the
    key. You add connections in Settings › Agent Connections. An LLM node's
    settings are a connection and a model:
  </p>
<pre><code>"config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }</code></pre>
  <p>
    The file stores only the settings you change. Anything you leave out uses
    the node's default, and a setting the node does not declare fails
    validation.
  </p>

  <h2>What a .pipe file looks like</h2>
  <p>This is the pipeline in the diagram above.</p>

<pre><code>{
  "components": [
    { "id": "chat_1", "provider": "rocketride.chat",
      "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" } },

    { "id": "agent_1", "provider": "rocketride.agent_rocketride",
      "config": { "instructions": ["Answer from the pages you read."], "max_waves": 10 },
      "input": [{ "lane": "questions", "from": "chat_1" }] },

    { "id": "llm_1", "provider": "rocketride.llm_openai",
      "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" },
      "control": [{ "classType": "llm", "from": "agent_1" }] },

    { "id": "memory_1", "provider": "rocketride.memory_internal",
      "config": {},
      "control": [{ "classType": "memory", "from": "agent_1" }] },

    { "id": "http_1", "provider": "rocketride.tool_http_request",
      "config": { "type": "rocketride.tool_http_request" },
      "control": [{ "classType": "tool", "from": "agent_1" }] },

    { "id": "response_1", "provider": "rocketride.response_answers",
      "config": { "laneName": "answers" },
      "input": [{ "lane": "answers", "from": "agent_1" }] }
  ],
  "project_id": "page-reader",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2
}</code></pre>

  <ul>
    <li><code>input</code> lists the lanes coming in: which lane, from which node.</li>
    <li><code>control</code> goes on the node being called. <code>from</code> names the caller, so the agent itself has no <code>control</code> entry.</li>
    <li><code>components</code> comes first. <code>project_id</code> is the pipeline's permanent id and the name of its file: letters, digits, <code>_</code> or <code>-</code>, with no dots.</li>
  </ul>

  <h2>Picking a store</h2>
  <div class="table-scroll">
  <table>
    <tr><th>You need</th><th>Nodes</th><th>How it works</th></tr>
    <tr><td>Search documents by meaning</td><td>Qdrant, RocketRide Vector</td><td>Chunks pass through an embedding node on the way in. Questions pass through the same one and similar chunks come back.</td></tr>
    <tr><td>Answers from tables</td><td>PostgreSQL, MySQL, RocketRide SQL</td><td>An LLM on a control connection writes SQL from the question and the node runs it.</td></tr>
    <tr><td>Answers from relationships</td><td>Neo4J, FalkorDB, RocketRide Graph</td><td>An LLM on a control connection writes Cypher from the question.</td></tr>
  </table>
  </div>
  <p>
    The three RocketRide nodes use a database that RocketRide manages. There
    is no host, user or password to enter.
  </p>

  <h2>Running a pipeline</h2>
  <p>An open pipeline has four tabs.</p>
  <div class="table-scroll">
  <table>
    <tr><th>Tab</th><th>What it holds</th></tr>
    <tr><td><strong>Design</strong></td><td>The canvas. The play button on a source node saves the pipeline and starts a run from that source.</td></tr>
    <tr><td><strong>Development</strong></td><td>Your runs, one section per source: Run and Stop, status, flow, trace, log, errors and replay.</td></tr>
    <tr><td><strong>Package</strong></td><td>How the pipeline is described and called: display name, description, store listing, and API Params, the settings a caller may set on each request.</td></tr>
    <tr><td><strong>Deploy</strong></td><td>Published versions, who each one is live for, and schedules.</td></tr>
  </table>
  </div>
  <p>
    A run is checked before it starts. A pipeline that fails validation, or
    names a connection you do not have, is refused with the node at fault.
  </p>
  <p>
    Outside the builder, the <code>rocketride</code> command does the same:
  </p>
<pre><code>rocketride validate pipelines/page-reader/page-reader.pipe
rocketride start --pipeline pipelines/page-reader/page-reader.pipe</code></pre>
  <p>
    <code>start</code> prints a token, the handle of that run. The SDKs return
    the same token from <code>use()</code>. A Chat source takes
    <code>chat()</code>. Webhook and Dropper sources take <code>send()</code>
    and file uploads.
  </p>
<pre><code>import { Question } from 'rocketride';

const { token } = await client.use({ filepath: './pipelines/page-reader/page-reader.pipe' });

const question = new Question();
question.addQuestion('What does https://example.com say?');
const result = await client.chat({ token, question });

await client.terminate(token);</code></pre>
  <p>
    The run stays up between calls. It ends when you terminate it or when it
    has been idle for its <code>ttl</code>.
  </p>

  <h2>Publishing and calling it</h2>
  <p>
    On the Deploy tab, <strong>Publish…</strong> makes a version of the saved
    pipeline and asks who gets it: you, one of your teams, or the store. A
    version never changes. Publishing a different version to the same audience
    replaces what they are served, and Rollback moves them back. Where the
    server reviews store listings, the store takes a version only after
    Submit for review is approved.
  </p>
  <p>
    Your organization needs a developer id before it can publish. A published
    pipeline is called by its address,
    <code>developerId.pipelineId</code>, with no file and no token to keep:
  </p>
<pre><code>const result = await client.submit({
  name: 'acme.page-reader',
  data: 'What does https://example.com say?',
});</code></pre>
  <p>
    A Webhook source also answers HTTP at
    <code>/webhook/&lt;address&gt;</code> with your API key in the
    <code>Authorization</code> header. API Params on the Package tab shows the
    call for your pipeline in JavaScript, TypeScript, Python and HTTP.
  </p>

  <h3>Schedules</h3>
  <p>
    A published pipeline can run on a schedule, set per source on the Deploy
    tab: every N minutes or hours, once a day, or on chosen weekdays. Chat,
    Webhook and Dropper sources take no schedule because they run when they
    are called. A source that listens, such as Telegram Bot, needs a run
    window, since it never finishes by itself.
  </p>

</div>

</body>
</html>
`;
