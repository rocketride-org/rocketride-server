# Run a pipeline and find out what went wrong

## Run it

| Step | rocketride_client call |
|---|---|
| Start | `{"method":"use","params":[{"filepath":"pipelines/my-id/my-id.pipe"}]}` returns `token` |
| Ask (chat source) | `{"method":"chat","params":[{"token":"<token>","question":"<text>"}]}` |
| Send text (webhook source) | `{"method":"send","params":["<token>","<text>"]}` |
| Stop | `{"method":"terminate","params":["<token>"]}` |

- `question` is plain text. If you pass an object, its `type` is lowercase: `"question"`.
- The result's keys are the `laneName` of the response nodes. A pipeline that ends in a store returns no answer, and that is correct.
- After an edit, terminate your run and start it again to test the new version.
- Stop only runs you started. When the user's app or screen is already running the pipeline, leave that run alone and test your own copy beside it: add `"token":"<project_id>-test"` to use, and terminate the copy after.

## Read the log

1. `{"method":"log.streams","params":[{"projectId":"<project_id>","source":"<source id>"}]}` lists the logs you may read. A `<stream>` below is `{"projectId":"<project_id>","source":"<source id>","owner":"<the entry's owner>","runKind":"<the entry's runKind>"}`, with the entry's `version` added when it has one.
2. `{"method":"log.chapters","params":[<stream>]}` shows each run with its time and outcome.
3. `{"method":"log.read","params":[<stream>,{"fromSeq":<beginSeq>}]}` shows the events. Look for `error` and failed counts.

`getTaskStatus(token)` gives the live counts of a run you hold: `completedCount`, `failedCount` and `errors`.

## Symptoms

| What you see | Cause and fix |
|---|---|
| `TASK_AUTH_REQUIRED`, or a connection missing | The node's `connection` name finds nothing. Use ask_user with kind "connection". |
| "input has unknown lane", "does not produce", "does not take" | The two nodes share no such lane. Check both with getService. |
| "is not a service on this engine" | Wrong provider name. Look it up in getServices(). |
| "exactly one llm" or memory | The agent recipe: `control` goes on the LLM and memory nodes. |
| Model refused or unknown | Take the model from the LLM node's getService list. |
| It runs, the result is empty | The last node before the response got nothing. Check that the source lane fits the input: text goes to `text`, files go to `tags`, chat goes to `questions`. An image, audio or video file goes to `image`, `audio` or `video` when a node takes that lane from the source, and to `tags` otherwise: both are right. |
| The file uploaded, but nothing came of it | A tick means it arrived. Read the log for a failed file. |
| "larger than 16777216 bytes" | One request to a built-in store, or one result from it, is over 16 MiB. If the error says "result", ask for fewer rows or leave the embeddings out. If it says "request", one chunk or row alone is too big: use a smaller `strlen`. |

Fix the cause you can see in the error or log. If neither shows one, say what you checked and what you don't know.
