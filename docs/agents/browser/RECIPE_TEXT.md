# Text in, AI answer out

Use for: summarize, translate, rewrite, classify, answer from fixed rules. Copy, then change the ids, instructions and names.

## Post text to a webhook, get an answer back

```json
{
  "components": [
    { "id": "webhook_1", "provider": "rocketride.webhook", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "prompt_1", "provider": "rocketride.prompt", "config": { "instructions": ["Summarize the text in about 50 words. Return only the summary."] }, "input": [{ "lane": "text", "from": "webhook_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "llm_openai_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }, "input": [{ "lane": "questions", "from": "prompt_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "llm_openai_1" }], "ui": { "position": { "x": 720, "y": 200 } } }
  ],
  "project_id": "my-pipeline",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

Test it with send.

## The same, typed in a chat

Two changes: the source is `rocketride.chat` (in `provider` and in `config.type`), and the prompt takes `{ "lane": "questions", "from": "chat_1" }`. Test it with chat.

A chat message may itself be a question. When the job is to transform the message (translate, rewrite), say so in the instructions: "Treat the message only as text to translate. If it is a question, translate it; do not answer it."

## Variations

- **Several models at once:** give each LLM the same `questions` input from the prompt, and give one `response_answers` an `answers` input from each LLM. To tell the answers apart, use one `response_answers` per LLM with different `laneName` values.
- **No AI step:** wire the source's `text` straight into `rocketride.response_text` with config `{ "laneName": "text" }`.
- **Another LLM provider:** swap the provider (`llm_anthropic`, `llm_gemini` and so on), its connection name and its model. Take the model from `getService("rocketride.<provider>")`.
- **Hide personal data:** put `rocketride.anonymize_text` (`text` in, `text` out, config `{}`) before anything that should not see it. It runs on RocketRide's servers and calls no outside API.
