# Agent: Anthropic

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-anthropic.webhook_1`, for each turn it sends to Anthropic. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Anthropic node (`rocketride.llm_anthropic`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Anthropic model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own Anthropic connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
