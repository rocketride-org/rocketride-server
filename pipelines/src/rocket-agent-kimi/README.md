# Agent: Kimi (Moonshot)

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-kimi.webhook_1`, for each turn it sends to Kimi (Moonshot). It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Kimi (Moonshot) node (`rocketride.llm_kimi`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Kimi (Moonshot) model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own Kimi (Moonshot) connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
