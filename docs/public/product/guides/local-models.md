---
title: "Run Agents on Local and Open-Weight Models"
sidebar_label: Local Models
description: "Point a RocketRide agent at Ollama or llama.cpp instead of a hosted API: node config, reaching the host from Docker, and the settings that matter for agents."
---

# Run agents on local and open-weight models

A RocketRide agent's model is a node. To run the agent on open-weight models you host yourself, swap the LLM node for one that talks to your local server. Nothing else in the pipeline changes. Two nodes cover the common servers:

- [`llm_ollama`](/nodes/llm_ollama) for [Ollama](https://docs.ollama.com/), with presets for Llama, Qwen, DeepSeek-R1, Mistral and Phi models.
- [`llm_openai_api`](/nodes/llm_openai_api) for any server that speaks the OpenAI chat API, including `llama-server` from [llama.cpp](https://github.com/ggml-org/llama.cpp), and LM Studio.

> **What was tested.** Ollama and llama.cpp were not installed on the machine this guide was written on, so no real local model was run. The configuration below was run against a stand-in OpenAI-compatible HTTP server on the host, with the engine in Docker (image `ghcr.io/rocketride-org/rocketride-engine`, engine 3.6.0.38, CLI and SDK 1.6.0). That proves the node config, the address the engine calls and the request parameters. It does not prove how well any specific model plans tool calls; see [What to expect from small models](#what-to-expect-from-small-models). The `llm_openai_api` connection setup below follows the 4.0 node's documentation and was not run.

## Ollama

Start Ollama and pull a model first, as its documentation describes (`ollama pull <model>`). Ollama serves an OpenAI-compatible API at `http://localhost:11434/v1`. It needs no real API key; the node sends a placeholder.

Use a preset profile and override only the server address. This agent uses the `qwen2_5-7b` preset (model tag `qwen2.5`):

```json
{
  "id": "llm_1",
  "provider": "llm_ollama",
  "config": {
    "profile": "qwen2_5-7b",
    "qwen2_5-7b": { "serverbase": "http://localhost:11434" },
    "parameters": {}
  },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

The rest of the pipeline is the agent from the [Upgrade page](/operate/upgrading#6-review-what-changed-with-rocketride-diff). The node adds `/v1` to the address if it is missing, so `http://localhost:11434` and `http://localhost:11434/v1` both work. For a model that has no preset, use the `custom` profile and name its tag:

```json
{
  "id": "llm_1",
  "provider": "llm_ollama",
  "config": {
    "profile": "custom",
    "custom": {
      "model": "qwen2.5:7b",
      "serverbase": "http://localhost:11434",
      "modelTotalTokens": 32768
    },
    "parameters": {}
  },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

Validate and run it exactly like a hosted agent: save the script from [Use RocketRide with Claude Code](/guides/claude-code#5-run-the-agent) as `run.py`, change `filepath='agent.pipe'` to `filepath='ollama-agent.pipe'`, and export `ROCKETRIDE_URI` and `ROCKETRIDE_APIKEY` for your local engine as that section shows. Without them the client connects to RocketRide Cloud. With the stand-in server in place of Ollama, this prints the server's reply:

```bash
rocketride validate ollama-agent.pipe
python run.py
```

```text
ollama-agent.pipe: valid

Summary: 1 file(s), 1 valid, 0 invalid
stand-in server reply
```

The stand-in server logged one request for each run, which shows what the node sends:

```text
/v1/chat/completions {'model': 'qwen2.5:7b', 'temperature': 0.0, 'max_tokens': None}
```

## llama.cpp and other OpenAI-compatible servers

Start `llama-server` with a GGUF model, an explicit port and a context size, as the [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) describes:

```bash
llama-server -m model.gguf --port 8080 -c 8192
```

Then point `llm_openai_api` at it. The server's address is not in the pipeline: add an OpenAI-compatible server connection in Settings > Agent Connections with the server's API root including `/v1` as its URL (`http://localhost:8080/v1`) and no key. After you validate the pipeline below, choose that connection for the node. In the node, set `model` to the name the server expects and `modelTotalTokens` to the context size you started it with:

```json
{
  "id": "llm_1",
  "provider": "llm_openai_api",
  "config": {
    "model": "local-model",
    "modelTotalTokens": 8192,
    "parameters": {}
  },
  "control": [{ "classType": "llm", "from": "agent_1" }]
}
```

When a configuration is saved, this node checks it against its schema only; it does not call the server. Agent Connections has no connection test for an OpenAI-compatible server either, so check it by running the agent with one question, as in the Ollama section.

`rocketride diff` shows exactly what changed between the two agents, so a model swap is a reviewable change:

```bash
rocketride diff ollama-agent.pipe llamacpp-agent.pipe
```

(The Ollama file in this test pointed at the stand-in server on host.docker.internal:11999. The llama.cpp server's URL is in its connection, so it is not in the diff.)

```text
Pipeline diff: 1 node changed

Nodes
  ~ llm_1 provider: llm_ollama -> llm_openai_api

Config
  llm_1
    - config.custom = {"model": "qwen2.5:7b", "modelTotalTokens": 32768, "serverbase": "http://host.docker.internal:11999"}
    + config.model = local-model
    + config.modelTotalTokens = 8192
    - config.profile = custom
```

## Reach the model server from a Docker engine

If the engine runs in Docker and the model server runs on the host, `localhost` inside the container is the container itself. Use `host.docker.internal` as the host name in `serverbase` or in the connection's URL (the diff above uses it). On Docker Desktop for Mac and Windows this name resolves to the host. In the test the engine container reached a server on the host at `http://host.docker.internal:11999`. On Linux you may need to add it with `--add-host=host.docker.internal:host-gateway` to `docker run`; that flag was not tested here. Also make sure the model server listens on an interface the container can reach, not only on `127.0.0.1` (check the listen-address setting in the server's documentation).

## Settings that matter for agents

The RocketRide agent does not depend on a server's native tool-calling feature. Each planning step asks the model for a JSON reply, either a list of tool calls or a final answer, and the agent checks it. A reply with nothing usable in it is sent back once with what was wrong. When some calls in a reply are usable, those run and the malformed ones are reported back to the model as skipped. If the model call fails, or the reply cannot be read, before the agent has gathered anything, the run answers `LLM error: ...`; after some work it writes a best-effort answer from what it gathered (see [`agent_rocketride`](/nodes/agent_rocketride)). So what matters is that the model reliably produces valid JSON:

- **Temperature.** `llm_ollama` and `llm_openai_api` default to `0`. Keep it. For reasoning models (names containing `qwen3`, `deepseek-r1`, `gpt-oss`, `qwq`, `magistral` or `-thinking`), `llm_ollama` uses `1.0` and `reasoning_effort` `low` unless you set them, so the model finishes with an answer. In the test, the `qwen3-latest` preset sent `temperature: 1.0` and the `qwen2_5-7b` preset sent `0.0`; setting `"temperature": 0.2` in the profile block overrode it.
- **Context.** Set `modelTotalTokens` to the context your server really runs with. For Ollama the context window is set on the Ollama side (its documentation uses a Modelfile with `PARAMETER num_ctx`), and `llama-server` takes `-c`. The agent puts the tool descriptions, memory summary and notes into every planning prompt, so a small context fills quickly.
- **Output tokens.** `modelOutputTokens` (at least 1,024) is the most the model may write in one reply. Reasoning models count their thinking against it, so set it well above the reply you expect or they can return nothing.
- **Limits on Ollama presets.** An `llm_ollama` preset fixes `modelTotalTokens` (128,000 for `qwen2_5-7b`) and has no `modelOutputTokens`. To set either, use the `custom` profile and put both in its block, for example `"custom": { "model": "qwen2.5:7b", "serverbase": "http://localhost:11434", "modelTotalTokens": 32768, "modelOutputTokens": 4096 }`.
- **Waves.** Lower `max_waves` on the agent node to bound how long a weaker model can keep planning. The default is 10.
- **Tools.** Give the agent few, clearly named tools. A smaller model chooses better between three tools than between thirty.

## What to expect from small models

A 7-billion-parameter model may follow the JSON reply format less reliably than a large hosted model. Test your agent on your own tasks with the model you plan to use, and compare against a hosted model by swapping the one LLM node. The comparison costs one config change and shows up in a `rocketride diff`. If a local model cannot hold the format, use a larger local model or keep hosted models for the agent's planning step.

Running a model locally avoids sending prompts to a hosted API. It does not by itself cut cost; that depends on your hardware and how busy it is, which this guide did not measure.

## Related

- [`llm_ollama`](/nodes/llm_ollama) and [`llm_openai_api`](/nodes/llm_openai_api): every field.
- [Self-host production agents](/operate/self-hosting/agents)
- [Upgrade](/operate/upgrading): reviewing a model swap with `rocketride diff`.
