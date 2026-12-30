# An app with AI behind it

When the request says pull, read, detect, score, answer or draft, that step is the point of the app. Build it as a pipeline and wire it in. A chatbot, coach or "somebody to ask" is a real model too, in any app, a game included: a chat pipeline (RECIPE_TEXT.md) the screen calls with what is on it. Scripted replies are not a chatbot.

## Order of work

1. create_app (Dashboard for lists and queues, Blank otherwise). Its answer shows the starter `src/App.tsx`; don't read it again.
2. Write the pipeline to `apps/<folder>/pipelines/<name>.pipe` (RECIPE_CHAIN.md, without its `save_1` node so nothing is saved before the person corrects it: webhook `image` straight into the vision node, no parse or OCR). `extract_data` needs its own LLM node, wired by `control`; validate and check_app do NOT notice when it is missing. So never call the app ready before a run has answered: use the pipeline with that filepath, send it text like the photo would hold, read the fields that come back, terminate. An error or empty fields means it is not done. Text tests the extraction only, not the photo reading: for that, ask_sample then try_sample a real photo, or say the photo step is untested.
3. Write the screen in one go, then check_app. Read RECIPE_UI.md (the look) and RECIPE_SCREEN.md (the structure and the shell components) first. Open ROCKETRIDE_UI_COMPONENTS.md only for a component it doesn't list.

## Call the pipeline from the screen

```tsx
import { Answer } from 'rocketride';
import { AppLayout, useShellConnection, useWorkspace } from 'shell';
import readPhoto from '../pipelines/read-photo.pipe';

const { client, isConnected } = useShellConnection();

async function read(file: File) {
	if (!client || !isConnected) throw new Error('Not connected yet.');
	const { token } = await client.use({ pipeline: readPhoto as never, useExisting: true, ttl: 900 });
	const bytes = new Uint8Array(await file.arrayBuffer());
	const result = (await client.send(token, bytes, { name: file.name }, file.type || 'image/jpeg')) as Record<string, unknown> | undefined;
	const entries = result?.answers as unknown[] | undefined;
	const answer = entries?.length ? Answer.fromEntry(entries[0]) : null;
	const rows = answer?.getJson();
	if (result?.error || !answer || answer.error || !Array.isArray(rows) || !rows.length) throw new Error('The photo could not be read.');
	return rows; // extract_data answers with one JSON item: [{ field: value }]
}
```

- For a chat source: `const q = new Question(); q.addQuestion(text); const r = await client.chat({ token, question: q }); Answer.fromResult(r).getText()` (`import { Answer, Question } from 'rocketride'`; check `.error` first).
- No API reference needed: `send(token, text)` sends text; the reply has one array per response node, under its `laneName` (`result.text?.[0]`, then JSON.parse if it is JSON); `terminate(token)` stops a run.
- Show progress, the error and a Retry. Always let people correct what the AI read before it is saved, and leave a field empty when it isn't on the photo.
- A screen that starts its pipeline on opening must not do it from an effect that lists its own "starting" flag, or any state it sets, as a dependency: setting it runs the effect again, which cancels the start, and the screen waits forever. Keep the flag in a ref:

```tsx
const started = useRef(false);
useEffect(() => {
	if (!isConnected) started.current = false; // a reconnect starts or reattaches
	if (!isConnected || started.current) return;
	started.current = true;
	void start(); // shows its own error, with a Retry that calls start() again
}, [isConnected]);
```

## Keep the records

- **For one person:** `const { appState, updateAppState, loaded } = useWorkspace()`. Wait for `loaded`.
- **For a team (a queue, a shared list):** the built-in database. Give the pipeline a `rocketride_sql` node with `"scope": "@org"`, a table name with the app's prefix, `"allow_execute": true` and `"input": [{ "lane": "questions", "from": "webhook_1" }]`: a node wired to nothing is left out of the run and every query fails. Try one query with rocketride_client on your test run's token. From the app:

```tsx
const db = { token, nodeId: 'db_1' };
await client.database.query({ ...db, sql: 'CREATE TABLE IF NOT EXISTS dock_queue (id text PRIMARY KEY, carrier text, status text)' });
await client.database.query({ ...db, sql: 'INSERT INTO dock_queue VALUES ($1, $2, $3)', params: [id, carrier, 'open'] });
const { rows } = await client.database.query({ ...db, sql: 'SELECT * FROM dock_queue ORDER BY id' });
await client.database.query({ ...db, sql: 'UPDATE dock_queue SET status = $1 WHERE id = $2', params: ['refused', id] });
```

Always pass values in `params`, never inside the SQL text. "My team" or "our queue" means shared; say so if you store per person.

## Before you answer

Check that every thing the request names exists and works in the app, and name anything that doesn't. A button that only records a choice (such as "File claim") must say that it only records it.
