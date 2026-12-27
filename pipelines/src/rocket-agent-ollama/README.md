# Agent: Ollama

An internal pipeline: the Rocket Builder agent calls it, as `rocketride.rocket-agent-ollama.webhook_1`, for each turn it sends to an Ollama server. It is not meant to be opened or run by hand.

- **Flow:** webhook, then the Ollama node (`rocketride.llm_ollama`), then the answers.
- **Model:** a per-call parameter (`model`), so this one pipeline serves every model the Ollama server has.
- **Connection:** the pipeline holds no key and no address. Its node names its connection, `"connection": "Ollama"`, and each call runs on the caller's own Ollama connection of that name, else their home team's, else the workspace's. The connection holds the server's address (`serverbase`, `http://localhost:11434/v1` unless it says another) and no key.

Every RocketRide server publishes it when it seeds (`seed/pipes.json`).
