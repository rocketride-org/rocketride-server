# Agent: Gemini

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-gemini.webhook_1`, for each turn it sends to Gemini. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Gemini node (`rocketride.llm_gemini`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Gemini model.
- **Thinking:** low (`"thinking_level": "low"`), so a file write takes seconds instead of minutes.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Google API key"`, and each call runs on the caller's own Google connection of that name (in its API key mode, holding a Gemini API key: the Gemini node takes that mode alone, so its connection's name is the Google standard name then the mode's title), else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
