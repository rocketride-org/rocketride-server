---
title: "Run agents on local models"
sidebar_label: Local Models
description: "Point a RocketRide agent at Ollama or llama.cpp instead of a hosted API: node config, reaching the host from Docker, and the settings that matter for agents."
---

# Run agents on local and open-weight models

A RocketRide agent's model is a node. To run the agent on open-weight models you host yourself, swap the LLM node for one that talks to your local server. Nothing else in the pipeline changes. Two nodes cover the common servers:

- [`llm_ollama`](/nodes/llm_ollama) for [Ollama](https://docs.ollama.com/), with presets for Llama, Qwen, DeepSeek-R1, Mistral and Phi models.
- [`llm_openai_api`](/nodes/llm_openai_api) for any server that speaks the OpenAI chat API, including `llama-server` from [llama.cpp](https://github.com/ggml-org/llama.cpp) and LM Studio.

## Ollama

Start Ollama and pull a model first, as its documentation describes (`ollama pull <model>`). Ollama serves an OpenAI-compatible API at `http://localhost:11434/v1`. The server's address is not in the pipeline: add an Ollama connection in Settings > Agent Connections with that address as its LLM URL. It takes no API key. Keep the name the screen offers, `Ollama`: the nodes below name it.

Choose a listed model. This node uses `gemma4:12b` (Gemma 4 12B):

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_ollama",
  "config": { "connection": "Ollama", "model": "gemma4:12b" },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

The rest of the pipeline is the [example agent](/guides/agent-to-production#the-agent): replace its `llm_1` node with one of the node configurations in this section and save the result as `ollama-agent.pipe`. The node adds `/v1` to the connection's address if it is missing, so `http://localhost:11434` and `http://localhost:11434/v1` both work; a new connection starts at `http://localhost:11434/v1`.

For a model that is not listed, set `model` to `custom` and put its settings in a `custom` block: the model's tag in `customModel`, the context you run it with in `modelTotalTokens`, and optionally `modelOutputTokens`:

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_ollama",
  "config": {
    "connection": "Ollama",
    "model": "custom",
    "custom": { "customModel": "qwen2.5:7b", "modelTotalTokens": 32768, "modelOutputTokens": 4096 }
  },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

Validate and run it like a hosted agent: save the script from [Run the agent](/quickstart/coding-agents#run-the-agent) as `run.py`, change `filepath='agent.pipe'` to `filepath='ollama-agent.pipe'`, and export `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` for your local engine as that section shows. Without them the client connects to RocketRide Cloud, which cannot reach a server on your machine.

```bash
rocketride validate ollama-agent.pipe
python run.py
```

## llama.cpp and other OpenAI-compatible servers

Start `llama-server` with a GGUF model, an explicit port and a context size, as the [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) describes:

```bash
llama-server -m model.gguf --port 8080 -c 8192
```

Then point `llm_openai_api` at it. The server's address is not in the pipeline: add an OpenAI-compatible server connection in Settings > Agent Connections with the server's API root, including `/v1`, as its URL (`http://localhost:8080/v1`). Keep the name the screen offers, `OpenAI-compatible server`: the node below names it. Copy `ollama-agent.pipe` to `llamacpp-agent.pipe` and replace its `llm_1` node with the one below. Set `model` to the name the server expects and `modelTotalTokens` to the context size you started it with:

```json
{
  "id": "llm_1",
  "provider": "rocketride.llm_openai_api",
  "config": { "connection": "OpenAI-compatible server", "model": "local-model", "modelTotalTokens": 8192 },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

Check the setup by validating `llamacpp-agent.pipe` and running it with one question, as in the Ollama section.

## Review the swap with rocketride diff

`rocketride diff` shows exactly what changed between the two agents, so a model swap is a reviewable change. With the custom Ollama node above in `ollama-agent.pipe`:

```bash
rocketride diff ollama-agent.pipe llamacpp-agent.pipe
```

With the Python client 2.0.0 this prints:

```text
Pipeline diff: 1 node changed

Nodes
  ~ llm_1 provider: rocketride.llm_ollama -> rocketride.llm_openai_api

Config
  llm_1
    ~ config.connection: Ollama -> OpenAI-compatible server
    - config.custom = {"customModel": "qwen2.5:7b", "modelOutputTokens": 4096, "modelTotalTokens": 32768}
    ~ config.model: custom -> local-model
    + config.modelTotalTokens = 8192
```

Both servers' addresses are in their connections, so only the connection names are in the diff. The command exits `1` because the behavior changed.

## Reach the model server from a Docker engine

If the engine runs in Docker and the model server runs on the host, `localhost` inside the container is the container itself. Use `host.docker.internal` as the host name in the connection's URL. On Docker Desktop for Mac and Windows this name resolves to the host. On Linux you may need to add it with `--add-host=host.docker.internal:host-gateway` to `docker run`. Also make sure the model server listens on an interface the container can reach, not only on `127.0.0.1` (check the listen-address setting in the server's documentation).

## Settings that matter for agents

The RocketRide agent does not depend on a server's native tool-calling feature. Each planning step asks the model for a JSON reply, either tool calls or a final answer. When the agent reaches `max_waves` without a final answer, or a planning reply is empty, it writes a best-effort answer from what it gathered (see [`agent_rocketride`](/nodes/agent_rocketride)). So what matters most is that the model reliably produces valid JSON:

- **Temperature.** `llm_openai_api` defaults to `0`. `llm_ollama` sends `0` unless you set one, except for reasoning models (a model marked with the reasoning capability, or a name containing `gpt-oss`, `deepseek-r1`, `qwen3`, `qwen4`, `qwq`, `magistral` or `-thinking`), where it sends `1.0` and `reasoning_effort` `low` so the model finishes with an answer. Set `"temperature"` in the node config to override it.
- **Context.** Set `modelTotalTokens` to the context your server really runs with. For Ollama the context window is set on the Ollama side (its documentation uses a Modelfile with `PARAMETER num_ctx`), and `llama-server` takes `-c`. The agent puts the tool descriptions, memory summary and notes into every planning prompt, so a small context fills quickly.
- **Output tokens.** `modelOutputTokens` (at least 1,024) is the most the model may write in one reply; without it the node asks for 4,096, or for `modelTotalTokens` when that is smaller. Reasoning models count their thinking against it, so set it well above the reply you expect or they can return nothing.
- **Limits on listed Ollama models.** A listed `llm_ollama` model fixes `modelTotalTokens` (256,000 for `gemma4:12b`) and has no `modelOutputTokens`. To set either, use `"model": "custom"` with the `custom` block shown above.
- **Waves.** Lower `max_waves` on the agent node to bound how long a weaker model can keep planning. The default is 10.
- **Tools.** Give the agent few, clearly named tools. A smaller model chooses better between three tools than between thirty.

## What to expect from small models

A 7-billion-parameter model may follow the JSON reply format less reliably than a large hosted model. Test your agent on your own tasks with the model you plan to use, and compare it with a hosted model by swapping the one LLM node. The comparison costs one config change and shows up in a `rocketride diff`. If a local model cannot hold the format, use a larger local model or keep a hosted model for the agent.

Running a model locally keeps prompts off hosted APIs. It does not by itself cut cost; that depends on your hardware and how busy it is, which this guide did not measure.

## Related

- [`llm_ollama`](/nodes/llm_ollama) and [`llm_openai_api`](/nodes/llm_openai_api): every field.
- [Production](/operate/self-hosting/production#run-agents-with-docker-compose): self-host agents with Docker Compose.
- [Upgrade from 3.6](/operate/self-hosting/upgrade-from-3-6#6-review-what-changed-with-rocketride-diff): reviewing changes with `rocketride diff`.
