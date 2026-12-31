---
description: "How RocketRide charges for pipeline work in tokens: what is charged, when it is charged and who pays."
---

# Billing

RocketRide charges for the work your pipelines do in **tokens**: one balance that every run draws from. This page explains what is charged, when, and who pays.

**The rule behind all of it:** you are charged for resources the platform itself measures. A pipeline's nodes can report other numbers for you to see, such as pages processed, but those numbers are never turned into a charge.

## What a token buys

The rates are set by RocketRide and can change; these are the defaults.

| What is charged   | How it is measured                                                                                              | Default rate            |
| ----------------- | --------------------------------------------------------------------------------------------------------------- | ----------------------- |
| **CPU time**      | CPU used by the engine running your pipeline, including any programs it starts (see non-container sampling note below) | 1 token per CPU-second  |
| **GPU inference** | Time a model spends running on a GPU for your request (OCR, transcription, embeddings, captioning and the like) | 5 tokens per GPU-second |
| **GPU memory**    | The model's GPU memory, for as long as it is running your request                                               | 2 tokens per GB-second  |

**Host-process CPU sampling residual (`--runtime=spawn`):** Container runtimes (Docker, Kubernetes) read CPU usage from the container's cgroup, which accounts for all processes in the container. On non-container hosts (`--runtime=spawn` on macOS, Linux, and Windows), the platform polls the engine's process tree via `psutil` every 250 ms (`CONST_METRICS_SAMPLE_INTERVAL`), reading the engine process's own CPU times plus each currently alive descendant. Short-lived child (or grandchild) processes that start and exit between two 250 ms samples, and child processes that detach from the engine's process tree, are not observed alive and are therefore not captured in CPU metrics or billed CPU time.

**Never charged:**

- memory held by the engine;
- time a request spends waiting, for example for a GPU or for another service;
- data you send in;
- AI model and network usage through a connection (model tokens read from the provider's own replies, bytes sent and received): it is recorded, not charged;
- any count or measurement a node reports about itself.

## When you are charged

- **Only while your pipeline is working.** CPU counts while a request is being handled, or while your own run is processing its source. An engine sitting idle, waiting for the next request, costs nothing.
- **Never for startup.** Loading models, installing dependencies and warming up happen before the pipeline reports that it is ready, and none of that is charged.
- **Close to real time.** Usage is totalled every 15 seconds and once more when a run ends, so your balance and a run's status keep up as it goes.

## Who pays

Usage is always charged to the **organization** of whoever made the request. It is also recorded against the user who made it and their team, so you can see who used what. A run started by a schedule or a listener, with no person behind it, is charged to the organization it runs for.

### Your own runs

When you run a pipeline yourself, the engine is yours alone. You pay for all of its working CPU, and for the GPU work your requests cause.

### Published pipelines and apps

A published pipeline or app is often served by **one shared engine** handling many people's requests at once. Each request pays for its own work:

- **GPU** work is charged to the request that asked for it.
- **CPU** is charged by what each request used. The engine measures how much CPU each request's own work took. The platform measures what the whole engine used in short samples. A sample in which some request was in flight is billable, and the engine's total over the billable samples is what gets billed; CPU the platform measures while no request is in flight is idle and nobody pays for it:
  - Each request's measured CPU, including the CPU of any programs it started, sets its share of the period in which the engine reports it. The platform can measure a started program's CPU in a different period than the one the engine reports it in, or after the request has ended. Measured in a billable sample, that CPU is shared among the requests that were in flight in that period, so the request that started the program does not always pay for it; measured in an idle sample, it is not billed at all.
  - Some CPU belongs to no single request (housekeeping, background work). That remainder is shared out **in proportion to how much each request used** in that period, never split evenly.
  - If the requests' own figures add up to more than the engine actually used, everyone's figure is scaled down, so the total charged is never more than the machine really used.
  - **Per-window bound and spill timing:** each caller's share for a 15-second billing window is capped at its in-flight wall time in that window times the engine's logical CPU count (and never more than what remains of its bound over the engine's life). When a caller's share hits that cap during the window's split, the excess spills to the window's other callers with remaining room, in proportion to their weights, and otherwise goes to nobody. If a request's tree is still unclaimed when the window's report runs, its raw share is reserved without applying a bound yet; when the claim lands *after* the report (`_settle_claim`), the reserved share is capped against the claimer's bound alone and any excess over that cap is charged to nobody rather than spilling retroactively to the window's other callers. As a result, when a bounded caller's claim lands after the report, the window's other callers do not absorb its capped excess (unlike when the claim lands before the report).
- **A request that wasn't running in a period pays nothing for that period.**

**Example:** in one 15-second period, request A used 2 CPU-seconds and request B used 6. The platform measured 10 CPU-seconds for the whole engine. The 2 extra seconds are split 25/75, the same as their usage, so A pays 2.5 CPU-seconds and B pays 7.5.

When you use someone else's published app, you pay for your usage. The app's publisher earns a share of what you pay.

## Running out of tokens

Your balance is checked when a run or request starts. If it is below what your plan allows, the request is refused with an "out of credits" error, and nothing is charged for it. Add tokens or change your plan, then try again.

Pipelines that are already running are told when your organization runs out: a scan or a listener stops at its next item. Work that was already in flight finishes and is charged, so your balance can end slightly below zero.

## Seeing your usage

- **A running pipeline's status** shows the tokens it has used so far, split into CPU, GPU inference and GPU memory. Usage through a connection is recorded, not charged, so it is not among them. On a shared engine, you see only your own share.
- **Your usage history** lists what you were charged, by pipeline or app and by who made the requests, with the number of requests.
