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
// TOOLS — the ONE stylesheet shared by the builtin introduction pages
// =============================================================================
//
// Every tools/<tool>/intro.ts page embeds INTRO_STYLE in its <style> element,
// so the four pages share one look: the RocketRide brand palette (sand paper,
// ink text, cyan only for state: selection rings, live dots, lane labels),
// one type scale, hairline rules instead of tinted panels.
//
// Host-safe: a plain string, importable by the VS Code extension host. The
// pages stay self-contained: no web fonts, images or other fetches (the font
// stacks name the brand faces first and fall back to local system faces).
// The rules for every page's own figures live here too, scoped by class, so a
// page carries no <style> of its own.
//
// Browser floor: Chrome 81 / Safari 13 (no :has, aspect-ratio, color-mix).
// =============================================================================

/** The intro pages' shared CSS (the contents of a <style> element). */
export const INTRO_STYLE = `
  :root {
    /* brand */
    --sand: #f0efe9;
    --sand-light: #f6f5f1;
    --sand-dark: #e8e7e1;
    --well: #dfded8;
    --ink: #0a0a0a;
    --ink-2: #5c5b57;
    --ink-3: #999894;
    --line: #deddd7;
    --line-2: #cecdc8;
    --cyan: #00a3d9;
    --cyan-ink: #075d7a;
    --night: #0f1923;
    --night-ink: #e7ecf1;
    --good: #1d7a46;
    --bad: #b3261e;

    /* type */
    --f-sans: 'Inter', ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
    --f-display: 'Mona Sans', 'Inter', ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
    --f-mono: 'Geist Mono', ui-monospace, 'SF Mono', 'Cascadia Code', Menlo, Consolas, monospace;

    /* shape */
    --r-inner: 6px;
    --r-card: 12px;
    --r-surface: 16px;

    /* legacy names (inline styles in page bodies still use these) */
    --bg: var(--sand);
    --surface: var(--sand-light);
    --ink-soft: var(--ink-2);
    --ink-faint: var(--ink-3);
    --accent: var(--cyan);
    --accent-soft: var(--sand-dark);
    --accent-border: var(--line-2);
    --accent-ink: var(--ink);
    --code-bg: var(--sand-dark);
    --warn: #8a5300;
    --radius: var(--r-card);
  }

  * { box-sizing: border-box; }

  html { -webkit-text-size-adjust: 100%; }
  body {
    margin: 0;
    padding: 0;
    background: var(--sand);
    color: var(--ink);
    font-family: var(--f-sans);
    font-size: 17px;
    line-height: 1.7;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  ::selection { background: rgba(0, 163, 217, 0.18); }
  a { color: inherit; text-decoration: underline; text-decoration-color: var(--line-2); text-underline-offset: 3px; }

  .wrap {
    max-width: 880px;
    margin: 0 auto;
    padding: 0 32px 112px;
  }
  .wrap > p, .wrap > ul, .wrap > ol { max-width: 720px; }

  /* ============================================================ */
  /* HERO — a headline on the page's own sand, no painted band     */
  /* ============================================================ */

  header.hero {
    background: var(--sand);
    color: var(--ink);
    padding: 88px 32px 8px;
  }
  header.hero .inner {
    max-width: 816px;
    margin: 0 auto;
  }
  header.hero .kicker {
    display: inline-block;
    font-size: 12px;
    font-weight: 600;
    line-height: 1.4;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--ink-2);
    margin-bottom: 20px;
  }
  header.hero .kicker::before {
    content: "";
    display: inline-block;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--cyan);
    margin-right: 10px;
    vertical-align: 2px;
  }
  header.hero h1 {
    margin: 0 0 24px;
    font-family: var(--f-display);
    font-size: 52px;
    line-height: 1.05;
    font-weight: 600;
    letter-spacing: -0.032em;
    color: var(--ink);
  }
  header.hero p.lede {
    margin: 0;
    max-width: 640px;
    font-size: 19px;
    line-height: 1.6;
    color: var(--ink-2);
  }

  /* ============================================================ */
  /* TYPOGRAPHY                                                    */
  /* ============================================================ */

  h2 {
    font-family: var(--f-display);
    font-size: 28px;
    font-weight: 600;
    line-height: 1.18;
    letter-spacing: -0.022em;
    margin: 72px 0 16px;
    padding-top: 32px;
    border-top: 1px solid var(--line-2);
  }
  h3 {
    font-family: var(--f-display);
    font-size: 20px;
    font-weight: 600;
    line-height: 1.3;
    letter-spacing: -0.012em;
    margin: 40px 0 10px;
  }
  .wrap > h2:first-child { margin-top: 56px; }
  h4 { font-weight: 600; }
  p { margin: 0 0 16px; color: var(--ink); }
  strong { color: var(--ink); font-weight: 600; }
  em { font-style: italic; }
  ul, ol { padding-left: 1.3em; margin: 0 0 16px; }
  li { color: var(--ink); margin-bottom: 8px; padding-left: 0.2em; }
  li::marker { color: var(--ink-2); }

  code {
    font-family: var(--f-mono);
    font-size: 0.86em;
    background: var(--sand-dark);
    border: 0;
    box-shadow: inset 0 0 0 1px var(--line);
    border-radius: 4px;
    padding: 0.12em 0.36em;
    color: var(--ink);
  }

  pre {
    font-family: var(--f-mono);
    background: var(--night);
    color: var(--night-ink);
    border-radius: var(--r-card);
    padding: 20px 24px;
    margin: 24px 0;
    overflow-x: auto;
    font-size: 13.5px;
    line-height: 1.65;
    tab-size: 2;
  }
  pre code {
    background: none;
    box-shadow: none;
    border: 0;
    padding: 0;
    color: inherit;
    font-size: inherit;
  }

  /* ============================================================ */
  /* CARDS, TABLES, CALLOUTS                                       */
  /* ============================================================ */

  .card {
    background: var(--sand-dark);
    border: 0;
    border-radius: var(--r-card);
    padding: 20px 24px 22px;
    margin: 20px 0;
  }

  .grid2, .grid3 {
    display: grid;
    gap: 8px;
    margin: 24px 0;
  }
  .grid2 { grid-template-columns: 1fr 1fr; }
  .grid3 { grid-template-columns: 1fr 1fr 1fr; }
  @media (max-width: 640px) { .grid2, .grid3 { grid-template-columns: 1fr; } }

  .grid2 .card, .grid3 .card { margin: 0; }
  .card h4 {
    margin: 0 0 8px;
    font-family: var(--f-display);
    font-size: 16px;
    line-height: 1.35;
    letter-spacing: -0.01em;
    color: var(--ink);
  }
  .card p { margin: 0; font-size: 15px; line-height: 1.6; color: var(--ink-2); }
  .card p + p { margin-top: 8px; }
  .card strong { color: var(--ink); }

  .table-scroll { overflow-x: auto; margin: 24px 0; }
  table {
    width: 100%;
    border-collapse: collapse;
    margin: 24px 0;
    background: none;
    border: 0;
    font-size: 15px;
    line-height: 1.5;
  }
  .table-scroll > table { margin: 0; }
  th, td {
    text-align: left;
    padding: 11px 16px 11px 0;
    border-bottom: 1px solid var(--line);
    vertical-align: top;
  }
  th:last-child, td:last-child { padding-right: 0; }
  th {
    background: none;
    color: var(--ink);
    font-weight: 600;
    border-bottom-color: var(--ink);
    white-space: nowrap;
  }
  tr:last-child td { border-bottom: 1px solid var(--line); }
  td { color: var(--ink-2); }
  td:first-child { min-width: 7em; }
  td strong, td code { color: var(--ink); }
  td code, th code { font-size: 0.9em; }

  .callout {
    border: 0;
    border-left: 2px solid var(--ink);
    background: none;
    border-radius: 0;
    padding: 2px 0 2px 20px;
    margin: 28px 0;
    max-width: 720px;
    font-size: 17px;
    line-height: 1.65;
    color: var(--ink);
  }
  .callout strong { color: var(--ink); }

  /* ============================================================ */
  /* DIAGRAMS — a well, like the site's stages                     */
  /* ============================================================ */

  .diagram {
    background: var(--well);
    border: 0;
    border-radius: var(--r-surface);
    padding: 36px 24px 22px;
    margin: 28px 0;
    text-align: center;
    overflow-x: auto;
  }
  .diagram .caption {
    font-size: 13px;
    line-height: 1.5;
    color: var(--ink-2);
    margin-top: 20px;
  }

  .flow {
    display: inline-flex;
    align-items: stretch;
    flex-wrap: wrap;
    justify-content: center;
  }
  .flow .node, .ctrl .node {
    background: var(--sand-light);
    border: 1px solid var(--line-2);
    border-radius: var(--r-inner);
    padding: 10px 16px 11px;
    min-width: 110px;
    box-shadow: 0 1px 2px rgba(10, 10, 10, 0.05);
  }
  .flow .node .t, .ctrl .node .t { font-weight: 600; font-size: 14px; line-height: 1.4; color: var(--ink); }
  .flow .node .s, .ctrl .node .s { font-size: 12.5px; line-height: 1.4; color: var(--ink-2); margin-top: 2px; }
  .flow .node.alt, .ctrl .node.alt {
    background: transparent;
    border: 1px dashed var(--ink-3);
    box-shadow: none;
  }
  .flow .node.alt .t, .ctrl .node.alt .t { color: var(--ink); }
  .flow .node.alt .s, .ctrl .node.alt .s { color: var(--ink-2); }
  .flow .arrow {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 0 10px;
    color: var(--ink-3);
    font-size: 18px;
    line-height: 1.2;
  }
  .flow .arrow .lane {
    font-family: var(--f-mono);
    font-size: 11px;
    color: var(--cyan-ink);
    margin-top: 0;
  }

  /* pipelines: an agent and the controls hanging below it */
  .ctrl { display: inline-block; text-align: center; }
  .ctrl .row { display: flex; justify-content: center; margin-top: 0; }
  .ctrl .row > * + * { margin-left: 12px; }
  .ctrl .stem { width: 0; height: 24px; border-left: 1px dashed var(--ink-3); background: none; margin: 0 auto; }

  /* ============================================================ */
  /* CHAT MOCK — a session transcript in a product window          */
  /* ============================================================ */

  .chatmock {
    max-width: 620px;
    margin: 0 auto;
    padding: 12px 18px;
    text-align: left;
    font-size: 13.5px;
    background: var(--sand);
    border-radius: var(--r-card);
    box-shadow: 0 0 0 1px var(--line-2), 0 14px 32px rgba(10, 10, 10, 0.08);
  }
  .chatmock .cm-msg {
    border-radius: 10px;
    padding: 9px 13px;
    margin: 10px 0;
    line-height: 1.55;
  }
  .chatmock .cm-msg.user {
    background: var(--sand-dark);
    border: 0;
    color: var(--ink);
    margin-left: 18%;
  }
  .chatmock .cm-msg.agent {
    background: none;
    border: 0;
    padding-left: 0;
    padding-right: 0;
    color: var(--ink);
    margin-right: 12%;
  }
  .chatmock .cm-tool {
    background: var(--sand-light);
    border: 1px solid var(--line-2);
    border-radius: 8px;
    margin: 10px 12% 10px 0;
    font-family: var(--f-mono);
    font-size: 12px;
    overflow: hidden;
  }
  .chatmock .cm-tool .head {
    display: flex;
    padding: 6px 12px;
    color: var(--ink-2);
    border-bottom: 1px solid var(--line);
    background: var(--sand-dark);
  }
  .chatmock .cm-tool .head > * + * { margin-left: 10px; }
  .chatmock .cm-tool .head .ok { color: var(--cyan-ink); margin-left: auto; }
  .chatmock .cm-tool .head .ok::before {
    content: "";
    display: inline-block;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--cyan);
    margin-right: 6px;
    vertical-align: 1px;
  }
  .chatmock .cm-tool pre {
    margin: 0;
    background: none;
    color: var(--ink-2);
    border-radius: 0;
    padding: 8px 12px;
    font-size: 12px;
  }
  .chatmock .cm-tool .add { color: var(--good); }
  .chatmock .cm-tool .del { color: var(--bad); }

  /* ============================================================ */
  /* APPS — the shell's screen zones, the publish rungs            */
  /* ============================================================ */

  .shellmock {
    display: grid;
    grid-template-columns: 150px 1fr 90px;
    grid-template-rows: 1fr 34px;
    gap: 4px;
    max-width: 560px;
    height: 230px;
    margin: 0 auto;
    padding: 4px;
    font-size: 13px;
    text-align: left;
    background: var(--sand);
    border-radius: var(--r-card);
    box-shadow: 0 0 0 1px var(--line-2), 0 14px 32px rgba(10, 10, 10, 0.08);
  }
  .shellmock > div {
    border: 0;
    border-radius: var(--r-inner);
    padding: 8px 10px;
    background: var(--sand-dark);
    color: var(--ink);
    line-height: 1.45;
  }
  .shellmock .client {
    background: var(--sand-light);
    border: 1px dashed var(--ink-3);
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--ink);
    font-weight: 600;
  }
  .shellmock .status { grid-column: 1 / span 3; display: flex; align-items: center; color: var(--ink-2); font-size: 12px; }
  .shellmock .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--cyan); display: inline-block; margin-right: 8px; }
  .shellmock .zone-label { font-weight: 600; margin-bottom: 4px; display: block; color: var(--ink); }
  .shellmock .zone-sub { font-size: 11.5px; color: var(--ink-2); }

  .rungs {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 8px;
    margin: 24px 0;
  }
  .rung {
    background: var(--sand-dark);
    border: 0;
    border-radius: var(--r-card);
    padding: 16px 18px 18px;
  }
  .rung .tag {
    font-family: var(--f-mono);
    font-weight: 500;
    font-size: 15px;
    color: var(--ink);
    display: block;
    margin-bottom: 6px;
  }
  .rung p { margin: 0; font-size: 14px; line-height: 1.55; color: var(--ink-2); }

  /* ============================================================ */
  /* NODES — the live node card, as the product draws it           */
  /* ============================================================ */

  .npcard {
    width: 360px;
    max-width: 100%;
    margin: 0 auto;
    background: var(--sand-light);
    border: 0;
    border-radius: var(--r-card);
    text-align: left;
    box-shadow: 0 0 0 1px var(--line-2), 0 14px 32px rgba(10, 10, 10, 0.08);
    font-size: 14px;
    overflow: hidden;
  }
  .npcard .head {
    display: flex;
    align-items: center;
    background: var(--sand-dark);
    border-bottom: 1px solid var(--line);
    padding: 12px 16px;
  }
  .npcard .head > * + * { margin-left: 12px; }
  .npcard .icon {
    width: 36px;
    height: 36px;
    border-radius: 8px;
    background: var(--ink);
    color: var(--sand);
    font-weight: 600;
    font-size: 12.5px;
    font-family: var(--f-mono);
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .npcard .ttl { font-weight: 600; color: var(--ink); font-size: 15.5px; line-height: 1.3; }
  .npcard .sub { font-size: 10.5px; letter-spacing: 0.08em; color: var(--ink-2); font-weight: 600; margin-top: 2px; }
  .npcard .glyphs { margin-left: auto; color: var(--ink-3); font-size: 16px; letter-spacing: 6px; }
  .npcard .body { display: flex; justify-content: space-between; padding: 12px 16px 6px; }
  .npcard .lane { padding: 5px 0; color: var(--ink); }
  .npcard .lane.out { text-align: right; }
  .npcard .auto {
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--ink-2);
    border: 1px solid var(--line-2);
    border-radius: 4px;
    padding: 0 4px;
    margin-right: 7px;
    vertical-align: 2px;
  }
  .npcard .sect { margin: 4px 16px 0; border-top: 1px solid var(--line); padding: 8px 0 4px; font-size: 13px; }
  .npcard .sect .lbl { font-size: 10px; font-weight: 600; letter-spacing: 0.08em; color: var(--ink-2); display: block; margin-bottom: 2px; }
  .npcard .toolrow { font-family: var(--f-mono); font-size: 12.5px; color: var(--ink); padding: 3px 0 3px 8px; }
  .npcard .invoke { text-align: center; color: var(--ink); padding: 8px 0 14px; }
  .npcard .invoke .cnt { font-size: 11px; font-family: var(--f-mono); color: var(--ink-2); margin-left: 5px; }

  /* ============================================================ */
  /* NUMBERED STEPS                                                */
  /* ============================================================ */

  .steps { counter-reset: step; margin: 28px 0; padding: 0; list-style: none; }
  .steps li {
    position: relative;
    padding: 0 0 24px 48px;
    margin: 0;
  }
  .steps li::before {
    counter-increment: step;
    content: counter(step);
    position: absolute;
    left: 0; top: 1px;
    width: 28px; height: 28px;
    border-radius: 50%;
    background: var(--ink);
    color: var(--sand);
    font-weight: 600;
    font-size: 13px;
    line-height: 28px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .steps li::after {
    content: "";
    position: absolute;
    left: 14px; top: 35px; bottom: 5px;
    width: 1px;
    background: var(--line-2);
  }
  .steps li:last-child::after { display: none; }
  .steps li .st { font-weight: 600; color: var(--ink); display: block; margin-bottom: 2px; letter-spacing: -0.005em; }
  .steps li .sd { font-size: 15px; line-height: 1.6; color: var(--ink-2); }

  footer {
    margin-top: 88px;
    padding-top: 20px;
    border-top: 1px solid var(--line-2);
    font-size: 13px;
    line-height: 1.6;
    color: var(--ink-2);
  }

  @media (max-width: 640px) {
    .wrap { padding: 0 20px 80px; }
    header.hero { padding: 56px 20px 8px; }
    header.hero h1 { font-size: 38px; }
    header.hero p.lede { font-size: 17px; }
    h2 { font-size: 24px; margin-top: 56px; padding-top: 24px; }
  }
`;
