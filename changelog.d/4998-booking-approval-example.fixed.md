- **examples, docs (the booking approval example saves a valid proposal)**: `python booking_approval.py request "<message>"`
  saves the agent's proposal under `pending/` and prints its id, where it printed "Nothing to approve." for every
  proposal. A failed agent run, or a reply that is not JSON, now stops it with the agent's error and exit status 1.
  The refund program in the human-in-the-loop guide and the answer snippets of the Python and TypeScript chat and
  examples pages read the answer with `Answer.fromResult` and check its `error`, where they made the whole answer
  entry the JSON value.
