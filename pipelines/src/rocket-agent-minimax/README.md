# Agent: MiniMax

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-minimax.webhook_1`, for each turn it sends to MiniMax. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the MiniMax node (`rocketride.llm_minimax`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every MiniMax model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own MiniMax connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
