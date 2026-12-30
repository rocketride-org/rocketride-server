# Tokens, cost and CPU

Two things are called tokens. The line under a chat answer counts the AI model's tokens, which the model's provider bills. The plan balance counts RocketRide tokens, which pay for server time. Never compare or add them.

Call getOrgId first and pass its result as <org>.

| The user asks | rocketride_client call |
|---|---|
| How many are left | billing.getCreditBalance ["<org>"] |
| What used them this month | billing.getUsageMonth ["<org>", <yyyymm>, <yyyymm>, "subject"], then the same with "app" |
| What used them on one day | billing.getUsageDay ["<org>", "<yyyy-mm-dd>", "subject"] |
| Which days | billing.getUsageDays ["<org>", "<first day>", "<day after the last>"] |

- Days are UTC. Figures arrive up to a minute late.
- RocketRide tokens pay for the server's CPU and GPU time while a pipeline works. A chat or webhook pipeline is charged nothing while it waits for a request. One whose source works by itself, such as reading files or listening for messages, is charged for the CPU it uses until it ends.
- A subject named rocketride.rocket-agent-... is this chat's own requests to the AI model. They pass through a pipeline on the server, so chatting here uses RocketRide tokens too, and long answers use the most.
- "No app" and "No publication" mean the use was not labelled. Say so and do not guess.
- "Admin role required" means only a workspace admin can see the breakdown. Give the balance and say that.
- Report the workspace's totals. Name another member's use only when an admin asks for it.

An app's screen runs in the visitor's browser, so its CPU is not measured and costs nothing. Only the pipeline runs an app starts are charged. Look in the app's files for pipeline calls. With none, say the app itself uses no tokens. With some, report the tokens of those runs.

There is no figure for one chat or one message. Say that plainly when asked for it.
