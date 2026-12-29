- **mcp (`get_services`, `credentials.types`)**: both catalogs come a page at a time, with `offset` and `limit`
  as `list_components` does, so an assistant reads every component and connection type instead of an answer cut
  at 40,000 characters. A page stops before 30,000 characters, so it is not cut unless one row alone is over
  40,000. `credentials.types` now answers `{types, total, offset, next_offset}` instead of a list, and
  `get_services` leaves out the icon table.
