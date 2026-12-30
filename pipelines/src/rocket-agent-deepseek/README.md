# Agent: Deepseek

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-deepseek.webhook_1`, for each turn it sends to Deepseek. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Deepseek node (`rocketride.llm_deepseek`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Deepseek model.
- **Thinking:** off (`"reasoning_effort": "none"`), so a file write takes seconds instead of minutes.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "DeepSeek"`, and each call runs on the caller's own Deepseek connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
