---
title: Use Cases
description: "What teams build with RocketRide, from document Q&A and webhooks to multi-agent triage and scheduled reports, each linked to a working example."
---

# Use Cases

Each use case below links to a working example, a runnable template or a guide
with a pipeline you can start. Pick the one closest to what you want to build
and change it from there.

## Answer questions and process documents

| Use case | Start from |
| --- | --- |
| Answer questions over your own documents (RAG): embed files into a vector store, then retrieve the relevant chunks for an LLM. | [RAG Pipeline](/examples/rag-pipeline) |
| Add a reranking step so the best chunks reach the LLM first. | [`rag-rerank-pipeline.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/rag-rerank-pipeline.pipe) |
| Pull specific fields out of files and return them as structured JSON. | [Document Extraction](/examples/document-extraction) |
| Read text and tables out of scanned images. | [OCR node](/nodes/ocr) |

## Put an AI step behind an API

| Use case | Start from |
| --- | --- |
| Give another program an HTTP endpoint that sends a question to an LLM and returns the answer. | [Webhook Pipeline](/examples/webhook-pipeline) |
| Offer the same pipeline as a chat window in the browser. | [Use the Chat UI variant](/examples/webhook-pipeline#use-the-chat-ui-variant) |
| Call RocketRide from your own Python or TypeScript code. | [Integrate with an SDK](/quickstart/sdk-integration) |

## Build agents with a manager and specialists

| Use case | Start from |
| --- | --- |
| Route support tickets: a manager agent hands each ticket to a billing or a technical specialist agent. | [`support-triage.pipe`](/examples/agent-templates) |
| Draft and review in a loop: a writer agent drafts, a reviewer agent checks, and the loop repeats until the reviewer accepts. | [`review-loop.pipe`](/examples/agent-templates) |
| Research a question: a lead agent splits it and a researcher agent reads pages with the HTTP request tool. | [`research-assistant.pipe`](/examples/agent-templates) |
| Qualify leads: an agent extracts company, role and team size from a message and scores the lead. | [`lead-qualification.pipe`](/examples/agent-templates) |
| Keep a person in charge of decisions: propose, approve, then execute. | [Human Approval and Review Loops](/guides/human-in-the-loop) |
| Run agents built with CrewAI or LlamaIndex inside a pipeline. | [Framework Agent Nodes](/guides/framework-agents) |
| Let an agent post to and read a Slack workspace. | [`slack-agent.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/slack-agent.pipe) |

## Run on a schedule and connect other tools

| Use case | Start from |
| --- | --- |
| Write a status report from a public data feed. | [`nightly-report.pipe`](/examples/agent-templates) |
| Run a deployed pipeline on a cron schedule, or start it now. | [Deployments: Schedules](/clients/typescript/deploy#schedules) |
| Trigger n8n workflows from a pipeline, or run a pipeline from n8n. | [n8n](/connect/n8n) |
| Let a coding agent or AI assistant build and run pipelines for you over MCP. | [Use from a coding agent](/quickstart/coding-agents) |

## Next steps

- New to RocketRide? Start with the [quickstart](/quickstart).
- Browse every node in the [nodes catalog](/nodes).
