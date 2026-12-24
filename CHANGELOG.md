# Changelog

## Unreleased

### Changed for API users

- **Amounts are exact decimals.** A number column with a fraction of at most 4 digits (`12.50`, `$1,234.50`) is now
  stored as `decimal(P,S)` instead of a double. Tables made by an earlier version keep their doubles.
- **Query results name the column types.** `POST /api/v1/query`, the MCP tool `query_sql`, table samples
  (`GET /api/v1/tables/{name}/sample`, also as of a snapshot) and snapshot diffs now return `types`, one per column
  (`long`, `int`, `double`, `float`, `decimal(18,2)`, `string`, `boolean`, `date`, `timestamp`, `timestamptz`).
- **A decimal value comes as text** (`"19.99"`, not `19.99`), so it stays exact in JSON. A decimal with no digits
  after the point, such as a sum of whole numbers (`decimal(38,0)`), comes as a number. Use `types` to tell an amount
  from text.
- A file preview's inferred type can be `decimal(P,S)`.

### Added

- **Excel workbooks are listed by sheet.** add-folder shows each sheet of an `.xlsx` or `.xlsm` file as a source with
  the reason it is not imported yet (its cells are read in a later version), and refuses unsafe or incomplete files
  with a plain sentence. `resink-catalog import book.xlsx` says to add its folder.
