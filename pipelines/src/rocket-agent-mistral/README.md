# Agent: Mistral AI

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-mistral.webhook_1`, for each turn it sends to Mistral AI. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Mistral AI node (`rocketride.llm_mistral`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every Mistral AI model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own Mistral AI connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
