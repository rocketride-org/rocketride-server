# Agent: Qwen

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-qwen.webhook_1`, for each turn it sends to Qwen. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Qwen node (`rocketride.llm_qwen`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Qwen model.
- **Connection:** the pipeline holds no key. Its node names its connection, `"connection": "Alibaba DashScope"`, and each call runs on the caller's own Qwen connection of that name, else their home team's, else the workspace's.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
