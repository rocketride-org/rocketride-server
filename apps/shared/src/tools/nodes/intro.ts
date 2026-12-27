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
// NODES TOOL — the introduction page CONTENT (ships with the tool)
// =============================================================================
//
// A complete standalone HTML document (own styles, no external fetches),
// rendered by the hosts' generic intro viewer. Host-safe: plain strings,
// importable by the VS Code extension host.
// =============================================================================

import { introHeader } from '../introHeader';
import { INTRO_STYLE } from '../introStyle';

/** Tab / panel title. */
export const INTRO_TITLE = 'Introduction to Nodes';

/** The complete standalone HTML document. */
export const INTRO_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Introduction to Nodes</title>
<style>${INTRO_STYLE}</style>
</head>
<body>

${introHeader('nodes', 'Nodes', 'A node is one step of a pipeline. The catalog covers most steps. When it has no node for yours, you write one in Python and publish it to your server.')}

<div class="wrap">

  <h2>What a node is</h2>
  <p>
    Every component in a <code>.pipe</code> file names a node in its
    <code>provider</code> field. A node takes data on typed lanes
    (<code>text</code>, <code>documents</code>, <code>questions</code>,
    <code>answers</code> and others) and writes data to lanes. A node can also
    offer tools that an agent calls.
  </p>
  <p>
    A node you write is used the same way as one from the catalog. Its id is
    <code>&lt;developerId&gt;.&lt;name&gt;</code>, for example
    <code>acme.clean_text</code>.
  </p>

  <div class="diagram">
    <div class="flow">
      <div class="node"><div class="t">rocketride.webhook</div><div class="s">catalog</div></div>
      <div class="arrow">&#8594;<span class="lane">text</span></div>
      <div class="node alt"><div class="t">acme.clean_text</div><div class="s">yours</div></div>
      <div class="arrow">&#8594;<span class="lane">text</span></div>
      <div class="node"><div class="t">rocketride.response</div><div class="s">catalog</div></div>
    </div>
  </div>

  <p>
    This section has no visual node editor. You write a node as files and
    publish it with the <code>rocketride</code> command.
  </p>

  <h2>When to write one</h2>
  <p>
    Look in the catalog first. Write a node when a step has to run inside the
    pipeline and nothing there does it: a connector to a system of your own, a
    file format, a rule specific to your business.
  </p>
  <p>
    A custom node starts private to you. A pipeline in an app for the store may
    use it once it is public. On RocketRide Cloud, RocketRide reviews it first;
    a self-hosted server has no review step.
  </p>

  <h2>What is in the folder</h2>
<pre><code>acme__clean_text/
  .rrnode             marker file: {"contract": 2}
  services.json       the manifest
  __init__.py         comments only, no code
  IInstance.py        required: the lane handlers and tools
  IGlobal.py          optional: set up once per pipeline
  IValidator.py       optional: extra checks on the configuration
  requirements.txt    optional: package names only
  clean_text.svg      optional: the icon</code></pre>
  <p>
    The folder is named after the node id with <code>.</code> written as
    <code>__</code>. The engine imports each class from the file of the same
    name. A source also needs an <code>IEndpoint.py</code>.
  </p>

  <h3>The manifest</h3>
  <p>
    <code>services.json</code> tells the server what the node is called, where
    its code is, which lanes it reads and writes, and what settings it has.
  </p>
<pre><code>{
  "title": "Clean Text",
  "protocol": "acme.clean_text://",
  "classType": ["text"],
  "capabilities": [],
  "register": "filter",
  "node": "python",
  "path": "nodes.acme__clean_text",
  "description": ["Trims text and can lowercase it."],
  "icon": "clean_text.svg",
  "lanes": {
    "text": ["text"]
  },
  "propertyDefinitions": {
    "clean_text.lowercase": {
      "type": "boolean",
      "title": "Lowercase",
      "default": false
    }
  },
  "properties": ["clean_text.lowercase"]
}</code></pre>
  <div class="table-scroll">
  <table>
    <tr><th>Field</th><th>What it sets</th></tr>
    <tr><td><code>protocol</code></td><td>The node id followed by <code>://</code>. A pipeline's <code>provider</code> is the id.</td></tr>
    <tr><td><code>path</code></td><td>The Python package the engine imports: <code>nodes.</code> plus the folder name.</td></tr>
    <tr><td><code>register</code></td><td><code>filter</code> for a node inside the flow, <code>endpoint</code> for a source.</td></tr>
    <tr><td><code>lanes</code></td><td>Each input lane and the lanes the node writes for it. A source uses the input lane <code>_source</code>. A node that is only a tool has none.</td></tr>
    <tr><td><code>classType</code></td><td>The node's categories. Include <code>tool</code> to let agents use it.</td></tr>
    <tr><td><code>propertyDefinitions</code>, <code>properties</code></td><td>The settings, and the ones shown in the node's form. The code reads a setting by the last part of its key.</td></tr>
    <tr><td><code>invoke</code></td><td>Optional. The nodes this one needs attached, such as an <code>llm</code>, with <code>min</code> and <code>max</code>.</td></tr>
  </table>
  </div>

  <h3>The handler</h3>
  <p>
    <code>IInstance</code> has one method for each lane the node reads:
    <code>writeText</code>, <code>writeDocuments</code>,
    <code>writeQuestions</code>, <code>writeAnswers</code>,
    <code>writeTable</code> and so on. Write the output with the same methods
    on <code>self.instance</code>.
  </p>
<pre><code>from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text: str):
        text = text.strip()
        if self.settings.lowercase:
            text = text.lower()
        self.instance.writeText(text)
        self.preventDefault()</code></pre>
  <p>
    After a handler returns, the engine forwards the original input.
    <code>preventDefault()</code> stops that. Call it last when the handler has
    written its own output.
  </p>
  <p>
    A source implements <code>scanObjects</code> in <code>IEndpoint.py</code>
    in place of lane handlers.
  </p>

  <h3>Agent tools</h3>
  <p>
    Decorate an <code>IInstance</code> method with
    <code>@tool_function</code> and add <code>tool</code> to
    <code>classType</code>. The method name is the tool name. One node can
    have lanes and tools.
  </p>
<pre><code>from rocketlib import IInstanceBase, tool_function


class IInstance(IInstanceBase):
    @tool_function(
        description='Trim a string.',
        input_schema={
            'type': 'object',
            'required': ['text'],
            'properties': {'text': {'type': 'string'}},
        },
    )
    def clean(self, args):
        return {'text': args['text'].strip()}</code></pre>

  <h2>Publish it</h2>
  <p>
    Zip the folder, with the folder itself at the top of the zip, and name the
    file <code>clean_text.rrnode</code>. Then upload it:
  </p>
<pre><code>rocketride deploy add clean_text.rrnode --kind node --deploy-to @me</code></pre>
  <p>
    Each upload is stored as the next version of the node.
    <code>--deploy-to</code> sets who is served that version:
    <code>@me</code>, a team, or <code>@public</code>. Without it the version
    is stored and nobody can use it yet.
  </p>
  <p>The upload needs two things:</p>
  <ul>
    <li>the <strong>Node: Publish</strong> permission on one of your teams</li>
    <li>a developer id for your organization, which is the first part of the node id</li>
  </ul>
  <p>The server refuses a package that has:</p>
  <ul>
    <li>more than one services file. A published node is one service. Some catalog nodes hold several, a published one cannot.</li>
    <li>a <code>protocol</code> or <code>path</code> that does not match the folder name</li>
    <li>no <code>IInstance.py</code>, or a class file that does not compile</li>
    <li>a requirement that is a URL, a local path or an index option</li>
    <li>a symlink, a C++ node, or an icon that is not a plain SVG drawing</li>
  </ul>

  <h2>Who can use it</h2>
  <p>
    The catalog and pipeline validation show a published node only to the
    people it is published to. A node on <code>@public</code> is shown to
    everyone on that server. A version may need a review before
    <code>@public</code> serves it.
  </p>
  <p>
    A pipeline does not hold a copy of the node. Each run uses the version
    published to the person running it, and is refused if no version is.
    Publish a different version and the next run uses it.
  </p>

  <h2>Where it runs</h2>
  <p>
    A node exists only on the server it was uploaded to. Its code runs inside
    the task of every run that uses it. The upload checks listed above read the
    package: the server compiles the class files and never runs them. They do
    not limit what the code can do when a pipeline runs.
  </p>
  <p>
    How a task is separated from the server is up to whoever operates it. A
    self-hosted server runs each task as a child process by default, or in a
    container or a Kubernetes Job when started with
    <code>--runtime=docker</code> or <code>--runtime=k8s</code>. Publish only
    code you would run yourself.
  </p>

  <h2>Test it</h2>
  <p>
    There is no test runner for a published node. Publish it to
    <code>@me</code>, add it to a small pipeline by its id, and run that
    pipeline:
  </p>
<pre><code>{ "id": "clean_1", "provider": "acme.clean_text", "config": {},
  "input": [{ "lane": "text", "from": "webhook_1" }] }</code></pre>
  <p>
    A run installs the node's requirements before it loads the node, and
    does not start if they cannot be installed.
  </p>

</div>

</body>
</html>
`;
