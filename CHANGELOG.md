# Changelog

## Unreleased

### Changed for API users

- **A replacement that loses a column waits.** A file that replaces its data set (not a month of an export) and no
  longer has a column the data set holds values in waits with the question `lost_columns`: "orders.csv no longer
  has the column amount_usd, which shop.orders has." The choices are `keep` (the data set stays as it is; the new
  import outcome `kept`) and `empty` (imported, the column empty for its rows). The data set stays as it is until the
  answer, and the answer holds for that content of the file only. CSV, Parquet, Excel sheets and SQLite tables alike.
- **A column that held values keeps its type**, also when it is empty now: only a column that never had a value
  takes the type of the first values that come.
- **Errors say it in a plain sentence first.** A value that does not fit its column names the file, the line and
  the value: `orders.csv, line 3: "abc" is not an amount (amount_usd). shop.orders is kept as it was. Correct the
  file and import again.` An unreadable file: `orders.csv could not be read as a CSV file.` (also Parquet and
  SQLite). The engine's own words follow after `\nDetails: `. No error advises dropping a data set any more.
- **What an import replaces is known first.** `POST /api/v1/sources/replacements` (`{"root": ...}`,
  `{"source_ids": [...]}` or `{"file": ...}` for a file chosen or dropped on the page) lists the imports that would replace rows of a data set, each with the rows it replaces;
  the page shows them with Replace and Cancel. A file preview has `into` (`exists`, `mode`, `rows`): a new data set,
  or the rows it replaces or adds to.
- **A preview with other column types saves nothing**: `POST /api/v1/sources/{id}/preview` with `column_types`
  shows the file read with them; only an import saves them. Close and Cancel in the Review panel throw them away.
- **One replacement is one version.** Iceberg writes a replacement as two snapshots (the old rows deleted, the new
  rows added). The `snapshots` of a table (`GET /api/v1/tables/{name}`, the MCP tool `describe_table`) now list one
  entry per write: a replacement is one entry with `operation` `overwrite`, its `deleted_records`, `added_records`
  and `total_records`, and the id of its last snapshot. The table list counts these. A query, sample or diff as of
  the step between is refused. Every write marks its snapshots with the property `resink.write`; snapshots written
  before are grouped by their shape. Snapshot ids are unchanged; version numbers in the page count the entries.
- **Query results name the data sets that have no rows at all**: `empty_tables` in `POST /api/v1/query` (not in
  the MCP tool `query_sql`).
- **A file is "changed" only when its content is**: a file saved again with the same content is no longer marked
  changed, and one written in the second it was imported is compared by its content.
- **Amounts are exact decimals.** A number column with a fraction of at most 4 digits (`12.50`, `$1,234.50`) is now
  stored as `decimal(P,S)` instead of a double. Tables made by an earlier version keep their doubles.
- **Query results name the column types.** `POST /api/v1/query`, the MCP tool `query_sql`, table samples
  (`GET /api/v1/tables/{name}/sample`, also as of a snapshot) and snapshot diffs now return `types`, one per column
  (`long`, `int`, `double`, `float`, `decimal(18,2)`, `string`, `boolean`, `date`, `timestamp`, `timestamptz`).
- **A decimal value comes as text** (`"19.99"`, not `19.99`), so it stays exact in JSON. A decimal with no digits
  after the point, such as a sum of whole numbers (`decimal(38,0)`), comes as a number. Use `types` to tell an amount
  from text.
- A file preview's inferred type can be `decimal(P,S)`.
- **An import result names its sheet or table.** Each result of `POST /api/v1/sources/import` (and of the CLI's
  `--json`) has `member`: the sheet of a workbook, the table of a SQLite file, `""` for a CSV or Parquet file. A
  workbook given as `file` gives one result per sheet; one CSV or Parquet file still gives a list of one.

### Added

- **A result says when a file is missing from it.** Above a query result, and above a data set's rows and its
  profile, one amber line names a file whose rows are not in a data set the result read, with a link to it:
  "Not complete: bank_statement_2026-11.csv waits for your answer, so its rows are not in bank.bank_statement."
  (or "could not be imported", "has changed since it was imported", "is not imported yet"; with several files, the
  first and "and 2 more"). A file left aside on purpose, or answered "keep the data set as it is", does not count;
  a query of an earlier version shows no line; the CSV download is as it was. An AI tool gets the same as
  `not_complete` (the sentence, at most 3 files, and how many more) from `query_sql`, `describe_table` and
  `list_tables`, and is told to name the missing file before it gives a total.
- **The AI can read earlier versions.** The MCP tool `query_sql` takes `as_of`
  (`{"shop.orders": "<snapshot_id>"}`, ids as `describe_table` lists them), within the same time and memory limits.
  An unknown id, or an id of another table, gets a sentence naming the table's versions; a query written with
  `AT (VERSION ...)` gets a sentence that points to `as_of`. Each version in `describe_table` (and
  `GET /api/v1/tables/{name}`) names the file or files whose import wrote it (`files`), for imports from now on.
- **A column's unit is shown with the column.** When an import found one currency for a column (`$4.10`, or an
  Excel currency format) or percentages, `list_tables` (`units`), `describe_table` and the table's Columns tab show it
  (`unit`). Tables imported before get it too, from the notes their last import kept. The numbers do not change.
  A table fed by several files shows the plain unit only when every file whose rows are in it gave that unit;
  otherwise it says what is known ("$ in 2 of 3 files; not stated in the others", "$ in 2 files, € in 1").
- **Columns filled only on the first line of each order.** An export with one line per item (a Shopify order
  export) fills an order's own fields (`Created at`, `Total`) on its first line only. The import now says so in a note
  ("... are filled only on the first line of each Name; ... Use Name to join the lines."), and `describe_table` names
  such columns with `only_on_first_line_of`. Nothing is filled in or changed. A column is named only when the file
  proves it: empty on every following line, and filled often enough on first lines that this is no accident.
- The MCP server's instructions say where to find a table's files, a column's unit and earlier versions.
- **Try with sample orders.** The first screen has a second choice: two small files that come with the app (2
  customers, 3 orders) go into a data set folder of their own, `sample_orders` ("Sample orders"; another name when
  the person has a `sample_orders`). A card on Home has three steps: see the total, load the next export (the same
  3 orders and 1 new one, which replaces them), and look at the earlier version; every number on it comes from a
  query that ran, shown with its SQL and "Open in Queries". "Remove the sample" removes what the sample made, and
  only that. A person who has data finds the link in Folders. It works offline. Its tables say in `about` (table
  list and table info, also for AI tools) that they are sample data. `GET`, `POST` and `DELETE /api/v1/sample`,
  `POST /api/v1/sample/next`. The sample's state is one row of catalog.db's `meta` table (its folder relative to the
  data folder), so it survives a backup and a restore; its files are written again from the package when missing.
  "Remove the sample" removes a table only while it is the one the sample made (the same Iceberg table id).
- **The first screen says where the data is kept**: "Your data sets are kept in <folder> on this computer. Nothing
  is uploaded.", and, when Claude is connected, "What Claude reads goes to Anthropic."

- **Excel workbooks are imported, one table per sheet.** add-folder makes a namespace per `.xlsx` or `.xlsm`
  workbook and a table per sheet (or per Excel Table on a sheet with several), with the CSV checks and what only a
  sheet knows: Excel's 15-digit numbers, number formats, dates by their format, durations with an added
  `(seconds)` column, codes with leading zeros, errors, merged cells, hidden rows. Unsafe or incomplete files are
  refused with a plain sentence.
- **One workbook on its own.** `resink-catalog import book.xlsx`, and choosing or dropping a workbook in the app,
  import all of its sheets as adding a folder with only that file would: the same names, the sheets left aside with
  why, the same questions. Its neighbours are not taken in, but the next month of an export already imported goes
  into the export's table. A file imported alone whose folder is added later is listed and imported once, under the
  folder.
- **Excel sheets of an export.** Sheets named by their period (`Aug 2026`, `Sep 2026`, or the month alone: `Aug`,
  `Okt`, `8月`; also `Q3`, `Week 32`) with the same columns are one table, each sheet appended as a file of an export
  is (`_source_file` is `book.xlsx#Aug 2026`). Month names are known in seven languages; a month without its year
  takes it from the workbook's name or the sheet's dates, or stays unknown. A renamed sheet goes on in its table only
  when half of the smaller sheet's rows prove it, otherwise it asks, and it says how many rows leave the table. A sheet with several tables, a cover sheet and a header
  in two rows under merged cells are recognised. Reading a 100,000-row sheet takes half the memory it did (about
  300 MB in all) and a quarter less time.
- **A workbook per month is an export.** Workbooks whose names differ only by the period (`sales_2026-08.xlsx`,
  `sales_2026-09.xlsx`) are one table per matching sheet, as CSV files of an export are, also mixed with CSV files
  of the same export. A workbook with one sheet of data is a table named after the file, not `sheet1`.
- **File names with a month's name** (`sales Aug 2026.csv`, `may_orders.csv`, `sales_Aug.xlsx`) are an export when at
  least two match in their columns, as dated names are. The join question is in plain words.
- **Numbers files** are listed as skipped, with how to export them to Excel; a Numbers package is one file.
- **Subtotal rows** between groups (`Subtotal East`, `Total for March`), in CSV files and sheets, are left out when
  their numbers prove it, with a note; otherwise the file waits.
- A date column whose new file has times becomes a timestamp, every value unchanged, in either order of import.
- MCP `list_sources` and `describe_table` give each source's `member` (a sheet, or a SQLite table).

### Fixed

- **A workbook chosen or dropped never goes into another file's data set.** A new workbook whose sheet would take
  the name of a data set another file imported (`orders.xlsx` in a second folder) replaced that data set's rows
  without a word. It is not imported now: the result says which file holds that data set, and in its folder in
  Folders it waits for another name, as files that want the same name always did.
- **A file put back after a failed import is "Already up to date".** When a file that could not be imported (or had
  gone away) is back to the content its data set holds, importing it again makes no new version and its error is
  over; when its folder is looked at, it no longer needs attention.
- **Rows that start with `#` are data.** DuckDB's sniffer could take `#` for a comment sign when many rows start with
  it (Shopify order names, `#1001`) and drop those rows without a word: an orders file whose Total row had an empty
  cell came back as the Total row alone. No line is a comment now, in CSV files and sheets.
- **Long whole numbers in CSV files keep every digit on Python 3.10.** DuckDB 1.5, which Python 3.10 gets, read a
  column of whole numbers larger than a 64-bit integer as a double and lost digits without a word; such a column is
  now `decimal(38,0)`, or text beyond 38 digits, as with DuckDB 2.
