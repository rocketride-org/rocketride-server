# Changelog

All notable changes to this project are documented in this file.

## [1.0.0]

### Breaking

- The **RocketRide API** credential holds your RocketRide API key (`rr_…`), an account key or a key scoped to one pipeline endpoint, and sends it as a Bearer token. Pipeline (`pk_…`) and task (`tk_…`) keys are no longer accepted by the server; re-enter the credential with an `rr_` key after upgrading.
- The **RocketRide** node calls `POST {baseUrl}/webhook/{address}`. Set the new **Pipeline Address** field (`developerId.pipelineId.source`); leave it empty only with a key scoped to exactly one pipeline endpoint.

### Changed

- The credential test calls the authenticated `GET /status`, so it checks the Base URL and the key together.
- A single result's token counts (`tokens`: `input`, `output`, `cache_read`, `cache_creation`, which the server adds for text and JSON answers) are under `_rocketride.tokens`. They are not lifted to the top level, where every other key is a pipeline lane.
- A call RocketRide refuses (no such pipeline, no access, no credits) fails the item, since the server now answers it `400`. The error's description is the server's message; under **Continue On Fail** the item's `error` has it after n8n's general one ("Bad request - please check your parameters").
- An agent's stop reason (`stop_reason`: `done`, `max_waves`, `empty_plan` or `error`) is under `_rocketride.agentStopReason`, not lifted as a lane. A failed model call or agent run is an `{"error": {...}}` entry in the answers lane, with what it billed inside it, so its tokens are not in `_rocketride.tokens`.

## [0.1.0]

- Initial scaffold of the RocketRide n8n community node (action node + RocketRide API credential).
