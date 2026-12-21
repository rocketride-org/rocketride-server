# Agent: OpenAI

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-openai.webhook_1`, for each turn it sends to OpenAI. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the OpenAI node (`rocketride.llm_openai`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every OpenAI model.
- **Connection:** the pipeline holds no key. Each call runs on the caller's own OpenAI connection, the one chosen for this pipeline in Agent Connections.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
