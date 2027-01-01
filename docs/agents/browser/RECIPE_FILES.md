# Files in: read, scan and extract

A file sent to a webhook or dropper arrives on the `tags` lane. `rocketride.parse` turns it into `text`, `table`, `image`, `audio` and `video`. Plain text sent with send arrives on the webhook's `text` lane and skips parse, so a pipeline that takes both wires both.

## Pull named fields out of a document

```json
{
  "components": [
    { "id": "webhook_1", "provider": "rocketride.webhook", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "parse_1", "provider": "rocketride.parse", "config": {}, "input": [{ "lane": "tags", "from": "webhook_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "extract_data_1", "provider": "rocketride.extract_data", "config": { "fields": [
      { "column": "order_number", "type": "text", "defval": "" },
      { "column": "amount", "type": "decimal", "defval": "" },
      { "column": "order_date", "type": "date", "defval": "" }
    ] }, "input": [{ "lane": "text", "from": "webhook_1" }, { "lane": "text", "from": "parse_1" }, { "lane": "table", "from": "parse_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "llm_openai_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }, "control": [{ "classType": "llm", "from": "extract_data_1" }], "ui": { "position": { "x": 480, "y": 360 } } },
    { "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "extract_data_1" }], "ui": { "position": { "x": 720, "y": 200 } } }
  ],
  "project_id": "my-extract",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

Field types: text, decimal, int, date, time, datetime, json, url, email, phone. `extract_data` calls the LLM itself, so the LLM has a `control` entry and no `input`.

## Read text from a photo or scan

webhook `tags` -> parse, parse `image` -> `rocketride.ocr` (config `{}`), ocr `text` -> `rocketride.response_text`. Also wire parse `text` -> response_text, so a PDF that already holds text works too. OCR runs on RocketRide's servers and needs no connection or cloud vision model.

## Long documents

`rocketride.summarization` (`text` in, `text` out, an LLM on `control`) summarizes a document too long for one LLM call.

## Testing

You can send text with send, but you cannot upload a file. Test the text path yourself. For a photo, recording or video, ask_sample gets one from the user and try_sample sends it to your running pipeline. For any other file, tell the user to try a real one in the pipeline's Playground, and say the file path is untested.
