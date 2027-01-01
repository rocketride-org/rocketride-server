# Bigger jobs: several steps, saved records, many items

## Plan it first

1. **Say the chain in plain words:** what comes in, what is worked out, what is kept, what comes out.
2. **Find the step most likely to fail** and check it before building the rest: is the data there, recent enough, allowed to be used, and does it show what the user wants to know? If it can't, say so and suggest a better source.
3. **Build one item end to end** and test it with a realistic example: one order, one photo, one address.
4. **Don't open with questions on a big idea.** When the real data needs access, a boundary, a key or a file the user hasn't given, build stage one on sample items and uploads: sample blocks, sample orders, a photo the user picks. Label them as samples. Put what the real data needs at the end of your answer, not in front of the build.
5. **Counting, measuring, matching or searching at volume** (lab images, hours of recordings, long lists)? PRO_JOBS.md first: it has methods that hold up, timed transcription included.
6. **Then grow it.** Tell the user what works now and what the next stage adds.

## Read, record, ask later

Photo or text in -> read it -> pull out facts -> save a row and return it. A second pipeline answers questions about them.

```json
{
  "components": [
    { "id": "webhook_1", "provider": "rocketride.webhook", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "vision_1", "provider": "rocketride.image_vision_openai", "config": { "connection": "OpenAI", "prompt": "List each item you see with its amount and price." }, "input": [{ "lane": "image", "from": "webhook_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "extract_data_1", "provider": "rocketride.extract_data", "config": { "fields": [{ "column": "item", "type": "text", "defval": "" }, { "column": "price", "type": "decimal", "defval": "" }] }, "input": [{ "lane": "text", "from": "vision_1" }, { "lane": "text", "from": "webhook_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "llm_openai_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }, "control": [{ "classType": "llm", "from": "extract_data_1" }], "ui": { "position": { "x": 480, "y": 360 } } },
    { "id": "save_1", "provider": "rocketride.rocketride_sql", "config": { "table": "my_items", "scope": "@me", "db_description": "One row per item bought." }, "input": [{ "lane": "answers", "from": "extract_data_1" }], "ui": { "position": { "x": 720, "y": 300 } } },
    { "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "extract_data_1" }], "ui": { "position": { "x": 720, "y": 120 } } }
  ],
  "project_id": "my-items-save",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

Behind an app where people correct the fields first (RECIPE_APP.md), leave `save_1` out: it inserts each row as soon as it is read. The app saves the corrected row itself.

Ask later: chat `questions` -> `rocketride.rocketride_sql` with the same `table` and `scope`, an LLM on `control`, its `answers` -> `response_answers`.

## What to use for each step

- **Judge or score** (fraud, risk, priority): put the rules in the instructions; ask for a score, a reason and what is missing. A person decides anything serious: it flags, it doesn't prove.
- **Compare with history:** an agent (RECIPE_AGENT.md) with `rocketride_sql` as a tool, so it can look up earlier rows first.
- **Same job for many items:** a pipeline has no loop. An app or a file folder source sends items one at a time. An agent handles a handful, not hundreds.
- **Fetching from a website or service:** `tool_http_request` returns text only, so it can't bring in images. Have the user upload them, or an app send them in.
- **A screen, camera or map:** an app over the pipeline (ROCKETRIDE_APPS.md). Build and test the pipeline first.
