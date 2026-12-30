# RAG: how it works, changes, and when answers are wrong

## Explaining it to the user

Documents go in by upload: the user opens the storing pipeline's Playground and drops files in, or posts them to its webhook. Nothing watches a folder or a website. Each file is read, split into short passages, turned into vectors and saved in the collection. Questions search that collection and the LLM answers from the passages found. Uploading and asking are separate pipelines, so a question typed into the storing pipeline finds nothing.

## Test it yourself

1. use the storing pipeline, then send a short text with one unusual fact in it.
2. use the asking pipeline, then chat a question about that fact. Then ask something the text does not cover: it should say so.
3. terminate both, and tell the user your test text is in the collection.

## Common changes

- **Other embeddings:** change the embedding node in both places to the same model: the storing side and the asking side. For OpenAI: `rocketride.embedding_openai` with config `{ "connection": "OpenAI", "model": "text-embedding-3-small" }`. Vectors from different models do not mix, so use a new collection name and tell the user to upload the documents again.
- **Hide personal data before storing:** put `rocketride.anonymize_text` (config `{}`) between parse and the splitter. Every `text` input of the splitter must come from it, or some text skips it. It takes `text` only, so parse's `table` lane still reaches the splitter as it is: remove that input when tables may hold personal data, and tell the user tables are then not stored. Documents stored earlier are unchanged.
- **Scans and photos:** add `rocketride.ocr` between parse's `image` lane and the splitter's `text` input.
- **Another vector database:** swap the store node on both sides for `qdrant`, `pinecone`, `chroma`, `postgres` or another one, with its connection name. Read its settings with getService.
- **Passage size:** the splitter's `strlen` (characters, default 512).

## "What is stored?", "is it empty?", "is my file in?"

Never answer from memory, and change or run nothing to find out. These calls answer it:

1. `{"method":"log.streams","params":[{"projectId":"<the storing pipeline's project_id>","source":"<its source id>"}]}` lists each log with its runs (`chapters`).
2. `{"method":"log.read","params":[{"projectId":"<project_id>","source":"<source id>","owner":"<owner>","runKind":"<runKind>"},{"fromSeq":<the latest run's beginSeq>,"maxBytes":250000}]}` shows how many files completed, how many failed, and the error. Add the entry's `"version"` beside `"runKind"` when it has one. While the result has `nextSeq`, call again with it as `"cursor"`, so a long run is read to its end. If it has `"truncatedAtSeq"`, the start of the run is gone: say the counts may be incomplete. For an earlier run, add `"toSeq"`: the next run's `beginSeq` minus 1.

Answer with the counts first, "1 file failed, 0 stored", then the reason in plain words. Add any test note you stored in this chat; a test run under another token logs under that token as its project_id. Say what you can't know: the log shows what was sent to the collection, not what is in it now, and old runs drop out of it. No runs in the log means nothing recorded, not an empty collection.

## Answers find nothing

Check in this order, and report what you found rather than guessing:

1. **Was it stored?** An upload tick means the file arrived, not that it was stored. Read the storing pipeline's log (RUN_AND_DEBUG.md) for failed files and the error.
2. **Same place?** `collection`, `scope` and embedding model must be equal in both pipelines.
3. **Score too strict?** Set `score` on the search node to 0.2. 0.2 is the lowest the store returns, and a right passage often scores under 0.4, so a higher score loses answers and does not stop made-up ones. The prompt's instructions do that.
4. **A general question?** "Summarize the key points" is close to no passage, so it finds nothing although documents are stored. Ask about a name, a date or a topic in them.
5. **A long table?** A price list is split every few rows, and only the first piece has the column names, so a late row can be missed. Say so plainly; OpenAI embeddings (above) find such rows more often.
