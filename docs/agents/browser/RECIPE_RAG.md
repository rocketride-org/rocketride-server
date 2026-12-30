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

Use the AI model the user already has. Take the provider, connection and model (and the `custom` block, when the model is `custom`) of an LLM node that works in their other pipelines, else a connection `credentials.list()` shows, with a model from `getService("rocketride.llm_<provider>")`. With no such connection, pick a provider and ask for it with ask_user kind "connection". Put them in place of `<provider>`, `<connection>` and `<model id>`.

```json
{
  "components": [
    { "id": "chat_1", "provider": "rocketride.chat", "config": { "hideForm": true, "mode": "Source", "type": "rocketride.chat" }, "ui": { "position": { "x": 0, "y": 200 } } },
    { "id": "embed_1", "provider": "rocketride.embedding_transformer", "config": { "profile": "miniLM" }, "input": [{ "lane": "questions", "from": "chat_1" }], "ui": { "position": { "x": 240, "y": 200 } } },
    { "id": "search_1", "provider": "rocketride.rocketride_vector", "config": { "collection": "my_docs", "scope": "@me", "score": 0.2 }, "input": [{ "lane": "questions", "from": "embed_1" }], "ui": { "position": { "x": 480, "y": 200 } } },
    { "id": "prompt_1", "provider": "rocketride.prompt", "config": { "instructions": ["Answer only from the provided documents. If they do not cover the question, say so.", "If no documents are provided, say: Nothing stored matches this question. Then ask for a more specific one, such as a name, a date or a topic. Never say that no documents were provided or that nothing is stored, because you cannot know that."] }, "input": [{ "lane": "documents", "from": "search_1" }, { "lane": "questions", "from": "search_1" }], "ui": { "position": { "x": 720, "y": 200 } } },
    { "id": "llm_1", "provider": "rocketride.llm_<provider>", "config": { "connection": "<connection>", "model": "<model id>" }, "input": [{ "lane": "questions", "from": "prompt_1" }], "ui": { "position": { "x": 960, "y": 200 } } },
    { "id": "response_answers_1", "provider": "rocketride.response_answers", "config": { "laneName": "answers" }, "input": [{ "lane": "answers", "from": "llm_1" }], "ui": { "position": { "x": 1200, "y": 200 } } }
  ],
  "project_id": "my-docs-ask",
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "schema": 2,
  "version": 1
}
```

## 3. Test both before you answer

1. use the storing pipeline; send 6-8 sentences you write, with one unusual fact near the end.
2. getTaskStatus(token): failedCount must be 0, or fix the error first.
3. use the asking pipeline. Chat a question about the fact, then one the text does not cover. terminate both.

Keep `score` at 0.2: right passages often score under 0.4. The prompt, not the score, makes it say "I don't know".

A search finds only passages close to the question, so a general one ("Summarize the key points", "What is this about?") finds nothing. Never suggest one, in your answer or on the app's screen. Suggest questions about a name, date, amount or topic: from your test note now, from their documents once they say what those cover.

Tell the user, by the names they see, which pipeline takes files and which takes questions, that your short test note is still in the collection beside their documents (say what it is about), and that a document over about 60 pages may fail to store. Ask them to say when they have uploaded.

If answers miss things or a store fails, read RAG_HELP.md.
