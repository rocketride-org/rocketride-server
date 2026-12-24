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
// APPDEV TOOL — the introduction page CONTENT (ships with the tool)
// =============================================================================
//
// A complete standalone HTML document (own styles, no external fetches),
// rendered by the hosts' generic intro viewer. Host-safe: plain strings,
// importable by the VS Code extension host.
// =============================================================================

import { introHeader } from '../introHeader';
import { INTRO_STYLE } from '../introStyle';

/** Tab / panel title. */
export const INTRO_TITLE = 'Introduction to Apps';

/** The header: the page's title and its one line. */
const HEADER = introHeader('apps', 'Apps', 'An app is a React UI that RocketRide loads, signs people into, and connects to your pipelines. This page covers making one, what its code looks like, and how it reaches people.');

/** The complete standalone HTML document. */
export const INTRO_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Introduction to Apps</title>
<style>${INTRO_STYLE}</style>
</head>
<body>

${HEADER}

<div class="wrap">

  <h2>What an app is</h2>
  <p>
    An app is a React and TypeScript project. RocketRide loads it in the
    browser and passes it the signed-in user and a connected client. The app
    uses that client to start pipelines on the server and show their results.
  </p>

  <div class="diagram">
    <div class="flow">
      <div class="node"><div class="t">Person</div><div class="s">in the browser</div></div>
      <div class="arrow">&#8594;</div>
      <div class="node"><div class="t">App</div><div class="s">your React UI</div></div>
      <div class="arrow">&#8594;</div>
      <div class="node"><div class="t">Pipeline</div><div class="s">runs on the server</div></div>
      <div class="arrow">&#8594;</div>
      <div class="node"><div class="t">Nodes</div><div class="s">the steps in a .pipe</div></div>
    </div>
  </div>

  <h2>Making an app</h2>
  <p>
    Choose <strong>New app</strong> in the Apps sidebar. The form asks for
    three things:
  </p>
  <ul>
    <li><strong>The frame.</strong> Tick any of <strong>Sidebar</strong>,
      <strong>Status footer</strong> and <strong>Tabs / Documents</strong>.
      The picture beside them shows the layout you get.</li>
    <li><strong>App name.</strong> Starts with a lowercase letter, then
      letters, digits, underscores and hyphens. It names the folder and
      becomes part of the app's id.</li>
    <li><strong>Display name.</strong> What people see.</li>
  </ul>
  <p>
    <strong>Create App</strong> writes a project that runs as it is, in a
    folder named <code>&lt;app name&gt;-ui</code>:
  </p>

  <div class="table-scroll">
  <table>
    <tr><th>File</th><th>What it is</th></tr>
    <tr><td><code>src/App.tsx</code></td><td>The root component. Start here.</td></tr>
    <tr><td><code>src/AppDescriptor.ts</code></td><td>What RocketRide loads: the id, the name and the root component.</td></tr>
    <tr><td><code>package.json</code></td><td>Dependencies, plus <code>appManifest</code>: id, name, description, icon, README, categories and mode (free by default).</td></tr>
    <tr><td><code>&lt;app name&gt;.rrapp</code></td><td>Open this file to open the app in the App Builder.</td></tr>
    <tr><td><code>icon.svg</code>, <code>README.md</code></td><td>Placeholders for the app's tile and its store listing.</td></tr>
    <tr><td><code>rsbuild.config.mts</code>, <code>tsconfig.json</code>, <code>src/index.ts</code></td><td>Build setup. Leave these alone.</td></tr>
  </table>
  </div>

  <h3>Working on it</h3>
  <p>
    Save a file and the preview reloads.
  </p>
  <ul>
    <li><strong>Builder mode</strong> (web). Tell the agent what to build. It
      creates the app and edits its files, and the app runs beside the chat.
      The bar over the app switches between Desktop and Phone, refreshes, and
      has <strong>Publish</strong>.</li>
    <li><strong>Coder mode</strong> (web) and <strong>VS Code</strong>. The
      app opens in the App Builder, which has three tabs.
      <strong>Design</strong> is the live preview at Desktop, Tablet or Phone
      size. <strong>Package</strong> holds the app's Identity, Assets, Build,
      Store, Requirements and Review. <strong>Deploy</strong> lists versions
      and who is on which one.</li>
  </ul>

  <h2>What the code looks like</h2>
  <p>
    The root component gets <code>isConnected</code> and
    <code>identity</code> as props and returns an <code>AppLayout</code>.
    The frame you ticked in the form is two props on it,
    <code>sidebar</code> and <code>showStatus</code>, so you can change it
    later.
  </p>

<pre><code>import React from 'react';
import type { ShellAppProps } from 'shell';
import { AppLayout } from 'shell';

const App: React.FC&lt;ShellAppProps&gt; = ({ isConnected, identity }) =&gt; (
  &lt;AppLayout showStatus&gt;
    &lt;h1&gt;Daybook&lt;/h1&gt;
    &lt;p&gt;Connected: {isConnected ? 'yes' : 'no'}&lt;/p&gt;
    &lt;p&gt;User: {identity?.displayName ?? 'not signed in'}&lt;/p&gt;
  &lt;/AppLayout&gt;
);

export default App;</code></pre>

  <h3>Calling a pipeline</h3>
  <p>
    A pipeline is a <code>.pipe</code> file, which is JSON. The scaffold's
    build lets you import one. Get the client from
    <code>useShellConnection()</code>, start the pipeline with
    <code>use()</code>, and keep the token it returns for the calls that
    follow.
  </p>

<pre><code>import { useShellConnection } from 'shell';
import { Question } from 'rocketride';
import summarizer from './summarizer.pipe';

// inside a component
const { client, isConnected } = useShellConnection();

async function ask(text: string) {
  if (!client || !isConnected) return;
  const { token } = await client.use({ pipeline: summarizer, useExisting: true });

  const question = new Question();
  question.addQuestion(text);
  return client.chat({ token, question });
}</code></pre>

  <p>
    <code>chat()</code> is for a pipeline that starts with a chat source. For
    other sources, send data with <code>client.send(token, data)</code> or
    files with <code>client.sendFiles(files, token)</code>.
  </p>

  <h2>Deploy and publish</h2>
  <p>
    Getting an app to people takes two steps, on the <strong>Deploy</strong>
    tab. In Builder mode, <strong>Publish</strong> over the app opens the
    same view.
  </p>

  <div class="grid2">
    <div class="card">
      <h4>Deploy</h4>
      <p>Packs the app's source and sends it to the server, which builds it as
      the next version: v1, v2, v3. A version never changes after that.
      Nobody sees it yet. If the build fails, the version's card opens the
      build log.</p>
    </div>
    <div class="card">
      <h4>Publish</h4>
      <p>Points an audience at one deployed version. A first release, an
      update and a rollback are all this one move, and nothing is rebuilt.
      Two audiences can be on different versions.</p>
    </div>
  </div>

  <p>
    <strong>Publish to&hellip;</strong> on a version card lists the audiences
    you can choose:
  </p>

  <div class="table-scroll">
  <table>
    <tr><th>Audience</th><th>Who gets the app</th></tr>
    <tr><td><strong>Me</strong></td><td>Only you. Use it to try the deployed build.</td></tr>
    <tr><td><strong>A team</strong></td><td>One row for each of your teams, by name.</td></tr>
    <tr><td><strong>Org: every member</strong></td><td>Your whole organization. Only org admins see this row.</td></tr>
    <tr><td><strong>Public: the app store</strong></td><td>Anyone, through the store.</td></tr>
  </table>
  </div>

  <p>
    Before it publishes, the confirmation lists the connections the version
    uses and any the audience is missing. <strong>Where this app is
    live</strong> shows each audience and its version.
    <strong>Unpublish</strong> stops serving the app to one audience and
    keeps every version. A version can be deleted once no audience is on it
    and it is not in review.
  </p>

  <h3>The store</h3>
  <p>
    A store listing needs a description, and at least one pricing plan unless
    its Mode on Package &gt; Store is Free. Package &gt; Requirements checks
    both.
  </p>
  <p>
    Where the server reviews store apps, a version must be approved before
    the store row opens. <strong>Submit for review</strong> is offered on the
    newest version only, and <strong>Withdraw</strong> cancels it. Messages
    with the reviewers are in Package &gt; Review. Publishing to Me, a team
    or the organization never waits on review.
  </p>

  <h3>The app's id</h3>
  <p>
    A deployed app is named <code>&lt;developerId&gt;.&lt;app name&gt;</code>,
    for example <code>acme.daybook</code>. The developer id belongs to your
    organization and an org admin registers it. The files carry the app name
    only, and the developer id is attached at deploy, so you can create and
    preview an app before the id exists. Deploying needs it.
  </p>

  <h3>More detail</h3>
  <p>
    The full guide is <code>.rocketride/docs/ROCKETRIDE_APPS.md</code> in
    the workspace.
  </p>

</div>

</body>
</html>
`;
