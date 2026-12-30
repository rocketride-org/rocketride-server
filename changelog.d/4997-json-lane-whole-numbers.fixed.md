- **engine (whole numbers past 64 bits on the json lane)**: a number written without a fraction or exponent, outside the
  64-bit ranges, that a double does not hold exactly is refused instead of rounded, so two different ids no longer come
  back as one number under success. Numbers a double holds exactly, such as 10^20, are kept as before. Send identifiers
  as strings.
