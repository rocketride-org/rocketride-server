# Agent: Qwen

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-qwen.webhook_1`, for each turn it sends to Qwen. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Qwen node (`rocketride.llm_qwen`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Qwen model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own Qwen connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
