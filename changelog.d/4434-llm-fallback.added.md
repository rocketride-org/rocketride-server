- **ai, agent_rocketride (backup models for an agent)**: an agent can have more than one `llm`
  node. The first is the primary; when it fails with a rate limit (429), a server error (5xx), a
  timeout or a lost connection, the next one answers, in order, and the run's log names the backup
  that answered. A bad key, a bad request or tools or media the model does not take are not sent to
  a backup, and with one `llm` node nothing changes. The built-in agent, CrewAI, LangChain,
  LlamaIndex and Deep Agents all reach the model through the same host, so failover applies to
  them (#4434).
