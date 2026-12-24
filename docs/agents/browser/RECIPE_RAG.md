# Answer questions from the user's documents (RAG)

Build two pipelines that share one collection: one stores documents, one answers questions. `rocketride.rocketride_vector` is built in, with no connection; use it unless the user names another vector database.

`collection`, `scope` and the embedding `profile` must match in both. `scope` is `"@me"` (private) or `"@org"` (the default: the organization). Use `"@me"` unless the user wants it shared; say which you chose.

## 1. Store documents

```json
{
  "components": [
    { "id": "webhook_1", "provider": "rocketride.webhook", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.webhook" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "parse_1", "provider": "rocketride.parse", "config": {}, "input": [{ "lane": "tags", "from": "webhook_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "split_1", "provider": "rocketride.preprocessor_langchain", "config": {}, "input": [{ "lane": "text", "from": "webhook_1" }, { "lane": "text", "from": "parse_1" }, { "lane": "table", "from": "parse_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "embed_1", "provider": "rocketride.embedding_transformer", "config": { "profile": "miniLM" }, "input": [{ "lane": "documents", "from": "split_1" }], "ui": { "position": { "x": 720, "y": 200 } } },
    { "id": "store_1", "provider": "rocketride.rocketride_vector", "config": { "collection": "my_docs", "scope": "@me" }, "input": [{ "lane": "documents", "from": "embed_1" }], "ui": { "position": { "x": 960, "y": 200 } } }
  ],
  "project_id": "my-docs-store",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

## 2. Ask questions

```json
{
  "components": [
    { "id": "chat_1", "provider": "rocketride.chat", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "embed_1", "provider": "rocketride.embedding_transformer", "config": { "profile": "miniLM" }, "input": [{ "lane": "questions", "from": "chat_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "search_1", "provider": "rocketride.rocketride_vector", "config": { "collection": "my_docs", "scope": "@me", "score": 0.2 }, "input": [{ "lane": "questions", "from": "embed_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "prompt_1", "provider": "rocketride.prompt", "config": { "instructions": ["Answer only from the provided documents. If they do not cover it, say so."] }, "input": [{ "lane": "documents", "from": "search_1" }, { "lane": "questions", "from": "search_1" }], "ui": { "position": { "x": 720, "y": 200 } } },
    { "id": "llm_openai_1", "provider": "rocketride.llm_openai", "config": { "connection": "OpenAI", "model": "gpt-6.2-sol" }, "input": [{ "lane": "questions", "from": "prompt_1" }], "ui": { "position": { "x": 960, "y": 200 } } },
    { "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "llm_openai_1" }], "ui": { "position": { "x": 1200, "y": 200 } } }
  ],
  "project_id": "my-docs-ask",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

## 3. Test both before you answer

1. use the storing pipeline; send at least 30 sentences you write, with one unusual fact near the end.
2. getTaskStatus(token): failedCount must be 0, or fix the error first.
3. use the asking pipeline. Chat a question about the fact, then one the text does not cover. terminate both.

Keep `score` at 0.2: right passages often score under 0.4. The prompt, not the score, makes it say "I don't know".

Tell the user, by the names they see, which pipeline takes files and which takes questions, that your test was a short note, and that a document over about 60 pages may fail to store. Ask them to say when they have uploaded.

If answers miss things or a store fails, read RAG_HELP.md.
