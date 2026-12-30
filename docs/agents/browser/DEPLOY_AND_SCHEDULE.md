# Keep a pipeline running on the server, and schedule it

A run started with use is for testing. To run without the user's browser, deploy it. Do it yourself: don't send the user to a Deploy card or a command line. A step below that changes something may stop for the user's OK by itself.

1. Test the pipeline with use and one realistic input first.
2. Write `pipelines/my-id/README.md`. A pipeline can't go live without a real one. It is the pipeline's listing wherever it is shared, so write it for a reader who has never seen it:
   - what it does, in one or two sentences
   - what to send, and the content type for a webhook
   - what comes back, field by field
   - an example call, with `YOUR_API_KEY` in place of a key

   Claim only what your test showed. Use text only: no images, no links to other files in the workspace. Web links are fine.
3. Name it in the .pipe, at the top level beside `"project_id"` and `"name"`: `"store": { "readme": "README.md" }`. When there is a `"store"` block already, add `"readme"` to it and leave the rest.
4. Deploy with one call: `deploy.add` with `[{"filepath":"pipelines/my-id/my-id.pipe","deployTo":"@me"}]`. It uploads the pipeline with its README, stores a new version and makes it live. `deployTo` is `"@me"`, or `"@<Team name>"` when the user asks for a team. The result has `artifact.version`. When the README is missing, empty or the starter text, nothing is stored and the error says what to write.
5. Terminate your test run. While it lives, it answers the address below instead of the deployed version.

A deployed chat or webhook pipeline starts when someone calls it, so it needs no schedule, and a schedule on it is refused. Only sources that start by themselves take one, such as `filestore_source` (reads the user's RocketRide files) and `scraper_beautifulsoup_source`.

## Tell the user how to call it

`POST {host}/webhook/<developerId>.<pipeId>.<source>` with the header `Authorization: Bearer YOUR_API_KEY`

- `<developerId>` comes from `developerStatus`, `<pipeId>` is the pipeline's `project_id`, `<source>` is the id of its webhook node.
- `{host}` is the RocketRide server: `https://api.rocketride.ai` on RocketRide Cloud, `http://localhost:5565` for a server on the user's own computer. When it is localhost or 127.0.0.1, say plainly that only programs on that computer can reach it. If you don't know which it is, say so and leave `{host}` in the example.
- The user makes the key under Settings > Account > API Keys. A `"@me"` deployment answers the user's own keys only.
- The address stays the same for every later version. Call it permanent only after the deploy worked. Before that it answers only while your test run lives, so say that.
- You can't call a web address from here. Say that the pipeline passed its test and that the address itself was not called.

## Schedule

`deploy.setSchedule` with `["<project_id>", "<source id>", "<cron>", "<team>", {"ttl": <seconds>}]`

| Wanted | Cron |
|---|---|
| every 15 minutes | `*/15 * * * *` |
| every 2 hours | `0 */2 * * *` |
| daily at 07:30 | `30 7 * * *` |
| chosen weekdays at 09:00 | `0 9 * * 2,4` (0 is Sunday; list days, don't use a range) |

- **A window such as 09:00 to 12:00:** cron sets only the start. `ttl` ends the run: 3 hours is `10800`. The ttl counts idle time, so a request near the end can extend the run past the end time. Say so.
- `deploy.preview` with `["<cron>", 3]` checks a cron and lists the next runs. These guides don't say which time zone the cron uses, so show the user those times instead of assuming.
- `deploy.pauseSchedule` with `["<project_id>", "<source id>", "<team>"]` stops it firing and keeps the cron and ttl. `deploy.resumeSchedule`, same arguments, brings it back.
- To clear a schedule, set the cron to `null`.

## Look at what is deployed

`deploy.list`, `deploy.get` (`["<project_id>", "<team>"]`), `deploy.versions` (`["<project_id>"]`) and `deploy.failures` (`["<project_id>"]`) only read. To go back to an older version, call `deploy.deploy` with `["<project_id>", <version>, "<team>"]`. A version stored without a README can't go live: deploy the pipeline again instead.

To remove an unused version, call `deploy.delete` with `["<project_id>", <version>]`. It may stop for the user's OK first, and it works only for a version `deploy.versions` marks `deletable`.

When the user only asks how it works, explain and change nothing.
