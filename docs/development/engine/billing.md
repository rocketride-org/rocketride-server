# Billing

RocketRide charges for the work your pipelines do in **tokens**: one balance that every run draws from. This page explains what is charged, when, and who pays.

**The rule behind all of it:** you are charged for resources the platform itself measures. A pipeline's nodes can report other numbers for you to see, such as pages processed, but those numbers are never turned into a charge.

## What a token buys

The rates are set by RocketRide and can change; these are the defaults.

| What is charged                                     | How it is measured                                                                                                                    | Default rate                                                 |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| **CPU time**                                        | CPU used by the engine running your pipeline, including any programs it starts                                                        | 1 token per CPU-second                                       |
| **GPU inference**                                   | Time a model spends running on a GPU for your request (OCR, transcription, embeddings, captioning and the like)                       | 5 tokens per GPU-second                                      |
| **GPU memory**                                      | The model's GPU memory, for as long as it is running your request                                                                     | 2 tokens per GB-second                                       |
| **AI model and network usage through a connection** | Measured by the platform as the traffic passes through it: model tokens read from the provider's own replies, bytes sent and received | Only where RocketRide sets a rate for that model or provider |

**Never charged:**

- memory held by the engine;
- time a request spends waiting, for example for a GPU or for another service;
- data you send in;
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
- **CPU** is charged by what each request used. The engine measures how much CPU each request's own work took. The platform measures what the whole engine used, and the engine's total is what gets billed:
  - Each request pays its own measured CPU.
  - Some CPU belongs to no single request (housekeeping, background work). That remainder is shared out **in proportion to how much each request used** in that period, never split evenly.
  - If the requests' own figures add up to more than the engine actually used, everyone's figure is scaled down, so the total charged is never more than the machine really used.
- **A request that wasn't running in a period pays nothing for that period.**

**Example:** in one 15-second period, request A used 2 CPU-seconds and request B used 6. The platform measured 10 CPU-seconds for the whole engine. The 2 extra seconds are split 25/75, the same as their usage, so A pays 2.5 CPU-seconds and B pays 7.5.

When you use someone else's published app, you pay for your usage. The app's publisher earns a share of what you pay.

## Running out of tokens

Your balance is checked when a run or request starts. If it is below what your plan allows, the request is refused with an "out of credits" error, and nothing is charged for it. Add tokens or change your plan, then try again.

## Seeing your usage

- **A running pipeline's status** shows the tokens it has used so far, split into CPU, GPU inference, GPU memory, and anything charged through a connection. On a shared engine, you see only your own share.
- **Your usage history** lists what you were charged, by pipeline or app and by who made the requests, with the number of requests.
