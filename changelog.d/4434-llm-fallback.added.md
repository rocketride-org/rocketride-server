- **ai, agent_rocketride (backup models for an agent)**: an agent can have more than one `llm` node.
  One is the primary; when it fails with a rate limit (429), a server error (5xx), a timeout or a
  lost connection, the next one answers. The run's log gets a warning naming the node that failed
  and the backup tried next; the line saying which backup answered is debug output only. The engine
  orders the nodes by node type name and then component id, not by the order they were connected. A
  bad key, a bad request or tools or media the model does not take are not sent to a backup, and
  with one `llm` node nothing changes. The built-in agent, CrewAI, LangChain, LlamaIndex and Deep
  Agents all reach the model through the same host, so failover applies to them (#4434).
