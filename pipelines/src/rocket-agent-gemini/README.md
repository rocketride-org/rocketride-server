# Agent: Gemini

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-gemini.webhook_1`, for each turn it sends to Gemini. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Gemini node (`rocketride.llm_gemini`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Gemini model.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Google Gemini"`, and each call runs on the caller's own Gemini connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
