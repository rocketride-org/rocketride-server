# Keep a pipeline running on the server, and schedule it

A run started with use is for testing. To run without the user's browser, deploy it. A step below that changes something may stop for the user's OK by itself.

1. `deploy.add` with `[{"filepath":"pipelines/my-id/my-id.pipe"}]` stores a new version and returns `artifact.version`.
2. `deploy.deploy` with `["<project_id>", <version>, "<team>"]` makes that version the live one. Team is `"@me"` or `"@<Team name>"`.

A deployed chat or webhook pipeline starts when someone calls it, so it needs no schedule, and a schedule on it is refused. Only sources that start by themselves take one, such as `filestore_source` (reads the user's RocketRide files) and `scraper_beautifulsoup_source`.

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

`deploy.list`, `deploy.get` (`["<project_id>", "<team>"]`), `deploy.versions` (`["<project_id>"]`) and `deploy.failures` (`["<project_id>"]`) only read. To go back to an older version, call `deploy.deploy` with its number.

When the user only asks how it works, explain and change nothing.
