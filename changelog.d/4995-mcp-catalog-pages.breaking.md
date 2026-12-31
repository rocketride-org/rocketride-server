- **mcp (`credentials.types` and `get_services` answer a page at a time)**: `credentials.types` answers
  `{types, total, offset, next_offset}` where it answered a bare list, and `get_services` answers one page of
  `services` with `total` and `next_offset`, without each component's `icon`. An MCP client reads the list from
  `types`, and gets the rest of either catalog by passing `next_offset` as `offset` until it is null.
