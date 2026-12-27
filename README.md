# resink-catalog

Resink Catalog: a desktop app that turns the CSV and Excel exports on your computer into tables you can query with SQL, and keeps every earlier version, so you can explain why a total changed and get last week's answer again. Free and open source (Apache-2.0).

**Status: preview.** The desktop app imports CSV and Excel files (`.xlsx`, `.xlsm`), keeps each change of a file as a new version, runs read-only SQL, and lets the Claude desktop app read your data sets. Parquet and SQLite files are also read, less tested. Sending the current version of a data set to Resink Cloud is an invitation-only preview.

The user guide is at [docs.resink.ai](https://docs.resink.ai/): [Install](https://docs.resink.ai/install) and [Quickstart](https://docs.resink.ai/quickstart).

## Install the desktop app

| System | Installer |
| --- | --- |
| macOS 11 or later, Apple chip | `Resink-Catalog-0.1.0-mac-apple-chip.dmg` |
| Windows 10 or 11, 64-bit | `Resink-Catalog-0.1.0-windows-x64-setup.exe` |

Download version 0.1.0 from the [download page](https://github.com/resink-ai/resink-catalog/releases/tag/desktop-v0.1.0). `SHA256SUMS` there lists the checksum of each file.

The app is not signed, so macOS and Windows warn the first time you open it. [Install](https://docs.resink.ai/install) has the steps for each system; they let this one app open, and your computer's protection stays on. Intel Macs are not supported. The app needs no account, no Python and no network.

## Quickstart

1. Open the app and click **Try with sample orders**. It puts the data sets `orders` and `customers` in its own folder, **Sample orders**, apart from your data (`sample_orders` in SQL).
2. Click **Show the total**: 3 orders, 6.00 USD. Or click **Queries** and run this query:

   ```sql
   SELECT COUNT(*) AS orders, SUM(amount_usd) AS revenue_usd FROM sample_orders.orders;
   ```

   Expected: **3 orders, 6.00**. Then run this one (Queries runs one query at a time):

   ```sql
   SELECT c.name, SUM(o.amount_usd) AS revenue_usd
   FROM sample_orders.orders o JOIN sample_orders.customers c ON o.customer_id = c.customer_id
   GROUP BY c.name ORDER BY c.name;
   ```

   Expected: North 3.00, South 3.00.
3. Click **Load the next export** (order 104, 4.00): "Replaced: 3 rows, now 4". The queries now give **4 orders, 10.00**; North 3.00, South 7.00. The **Versions** tab of `orders` lists version 1 with 3 rows and version 2 with 4.
4. Click **Open the earlier version**: 6.00 USD, while the current version still gives 10.00. An earlier version is read only.
5. **Remove the sample** removes the folder **Sample orders** and nothing else. **Add your files** brings in your own. If a file cannot be imported, a result that misses its rows says so above it, for example "Not complete: orders.csv could not be imported, so its rows are not in shop.orders."

The [Quickstart](https://docs.resink.ai/quickstart) has every step with the screens.

### Connect Claude

In the app, click **Connect**, then **Connect Claude**. Quit Claude completely and open it again, then ask it: "What data sets do I have?" For the total, ask in your own words: 3 orders and 6.00, then 4 orders and 10.00 after the next export. What Claude reads is sent to Anthropic as part of your chat; it cannot import, change or delete anything.

## The app

- **Home:** whether anything needs your attention, counts and the last imports.
- **Data**, with **Data sets** (each data set with its tabs **Rows**, **Columns**, **Notes**, **Versions** and **Data profile**, and the buttons **Open in Queries**, **Rename** and **Delete…**) and **Folders** (add a folder or a file, review what was found, answer the files that wait for you).
- **Queries:** read-only SQL, one `SELECT` at a time, Ctrl+Enter or **Run**. Write a data set as `folder.name`, or by its name alone in the folder chosen under **Folder for names alone**.
- **Connect:** Claude and other AI tools.
- **Settings:** theme, **Backup** and **Restore**, and under **Advanced** the version and the data folder.

## Privacy, data and limits

- **Privacy.** Using the app on your computer makes no outgoing connection. Nothing is uploaded unless you press the button that names what is sent and where. Your files are read, never changed.
- **Where data is kept.** In `~/.resink-catalog` (Mac) or `C:\Users\<you>\.resink-catalog` (Windows), shown under **Settings**, **Advanced**, **Data folder**.
- **Delete.** A data set: **Delete…** on its page deletes it with all its versions; the files it came from stay. Everything: disconnect Claude under **Connect**, quit the app, delete the data folder and uninstall the app. The folder is hidden in Finder: in Finder choose **Go**, then **Go to Folder**, and type `~/.resink-catalog`.
- **Limits.** The Queries screen shows up to 1,000 rows (**Download CSV** has them all). Workbooks that would unpack to more than 1 GB, and password-protected ones, are refused. `.xls`, `.xlsb`, `.ods` and Numbers files are not read; the app says how to save them as `.xlsx`.
- **Backup and restore.** **Settings**, **Backup**, **Back up now…**; to restore, **Choose a backup…**, then **Replace my data**. What you had is kept under **Earlier states**. A backup can be restored on this or another computer, into any folder. Your original files are not part of it. After a restore on another computer, connect Claude again there, and sign in to the cloud again if you use it: neither is part of a backup.
- **Known issues.** Unsigned app; no automatic updates; Linux and Intel Macs are not part of the preview; on Windows PCs where Smart App Control or company policy blocks unsigned apps, it cannot be installed.
- **Resink Cloud** is an invitation-only preview, free during the preview, with fixed limits of 5 GB stored and 1 GB received a day. Without an invitation the app shows no cloud button and sends nothing. With one, add the invited address under **Settings**, **I have an invitation**, then **Connect**, and **Sign in**. A data set's **Cloud** tab then has **Send to cloud…**: it shows a review first (data sets, versions, size, destination and your use of the limits), and nothing is sent before you press **Send**. A data set that misses a file's rows has its "Not complete" line in the review too; it does not stop **Send**. It sends a one-time copy of the current version of the data set, whole. An earlier version cannot be chosen, and the preview has no streaming: nothing is sent again until you send again. When the connection breaks while the cloud saves, the result says "We do not know yet whether the cloud saved shop.orders. Check again before you send." with the button **Check again**, which asks the cloud and then says Sent or Not sent. While the cloud is in maintenance, a send waits a minute or two and goes through; when maintenance lasts longer, the result is "Not sent: the cloud is in maintenance right now. Send again in a few minutes. Nothing changed in the cloud."

  The cloud preview runs on one machine and can be offline at times. Do not send confidential data. What you send stays in the cloud until you ask us to delete it: write to contact@resink.ai. We delete it from the cloud and then from our encrypted backups. Deleting a data set in the app does not delete it in the cloud.
- **Support and feedback.** [GitHub issues](https://github.com/resink-ai/resink-catalog/issues) or [contact@resink.ai](mailto:contact@resink.ai). Please do not send real customer data.

## Advanced: command line and developers

Nothing below is needed for the desktop app. It describes the command line, the HTTP and Iceberg REST APIs, MCP, the Python API and development. Building the desktop app: [`desktop/README.md`](desktop/README.md).

### Install the command line

The command line is not on PyPI and not part of the desktop download. It can be installed straight from the repository; this builds the web UI while installing, so it needs Node.js 20+ and npm:

```bash
uv tool install git+https://github.com/resink-ai/resink-catalog  # or: pipx install git+https://github.com/resink-ai/resink-catalog
resink-catalog serve                  # http://127.0.0.1:8765, opens the browser
```

Without Node the git install stops with a message saying so, instead of installing a catalog with no UI. Set `RESINK_CATALOG_NO_UI=1` to install without the UI on purpose (the API, CLI and MCP still work).

Python 3.10 or newer. The command line and the desktop app use the same data folder, so they see the same data sets.

### Run from a source checkout

```bash
uv sync
uv run resink-catalog serve            # http://127.0.0.1:8765, opens the browser
uv run resink-catalog serve --port 0 --no-browser   # free port, no browser
```

The first line printed is the URL with your access token. The token is created on first start and kept in `~/.resink-catalog/token` (mode 0600); set `RESINK_CATALOG_HOME` or pass `--home` to use another directory.

Security model:
- Listens on `127.0.0.1` only. The host cannot be changed.
- Every route except `GET /healthz` needs the token (`Authorization: Bearer <token>`); the page's own files carry no data and are public.
- Requests whose `Host` header is not loopback are refused (DNS rebinding).

### The web UI

`resink-catalog serve` prints a link and opens it. The link carries the access token in the URL *fragment* (`/#token=...`), which browsers never send to any server. The page keeps it in memory and in `sessionStorage` (this tab, this origin including the port), removes it from the address bar, and sends it as a Bearer header. There is no cookie: a cookie would go to every service on `127.0.0.1`, whatever its port. Browser requests with another `Origin` are refused.

- **Data sets** (under **Data**): the list, and per data set the tabs **Rows**, **Columns**, **Notes**, **Versions** (one per import that changed it; a replacement is one version), **Data profile**, and **Cloud** in an app connected with an invitation.
- **Folders** (under **Data**): add a folder to get a proposal (nothing is imported), review a file, change inferred column types, import one file or all pending ones. A folder of databases (a subfolder per database) gets one namespace per subfolder, named after it; files directly in the folder go to the namespace named after the folder. If two files want the same table name in one namespace, both wait with the status `clash` and you choose a table name for each (here, or `resink-catalog import FILE --table ns.name`): nothing is renamed for you.
- **Queries:** read-only queries with Ctrl+Enter or **Run**; one `SELECT` only. Choose a namespace under **Folder for names alone** to write plain table names (`select count(*) from customer`).
- Light and dark themes follow the system, or can be forced with the button (remembered).

Column types can also be set from the command line: `resink-catalog preview sales.csv` shows what was inferred, and `resink-catalog import sales.csv --type id=string --type day=date` overrides it (types: string, long, double, boolean, date, timestamp). The choice is remembered for later imports of that file. A type cannot change on a table that already exists.

From a source checkout the UI has to be built once (Node 20+): `scripts/build_ui.sh`. Wheels and sdists already contain it, and building from a tree without it (the git install, `uv build`) builds it first.

### Renaming and dropping tables

```bash
resink-catalog rename shop.customers crm.clients      # the files it came from follow the new name
resink-catalog drop shop.orders --yes                 # deletes the table's data
resink-catalog scan                                   # lists files whose table was dropped
resink-catalog scan --reimport-dropped                # ... imports them again
resink-catalog scan --forget-dropped                  # ... or stops tracking them
resink-catalog forget shop.orders                     # stop tracking one table's files (or a file's path)
```

The web UI has **Rename** and **Delete…** on a data set's page, and **Import again** and **Forget** on a file whose data set was deleted (Folders). A rename or drop made through the Iceberg REST catalog (DuckDB, PyIceberg) updates the same state.

- **Rename:** the source files, tags, notes and push state of the table follow it, so importing a changed file updates the renamed table instead of creating the old name again.
- **Drop:** the table and its data are deleted. Its source files stay as sources with the status `dropped` (also when the table was dropped behind the catalog's back: scan finds that). Tags and notes are kept for when the table comes back. A forgotten file is not proposed again by `add-folder` or `scan`; importing it by name brings it back.

### SQLite databases

A `.sqlite`, `.sqlite3`, `.db` or `.db3` file is one database: `resink-catalog import shop.sqlite` (or add its folder) makes one namespace, named after the file, with one table per table. The file is only read.

- **Types.** Each column keeps the type its declaration says when every value fits it: INTEGER and BOOLEAN become long (SQLite's BOOLEAN is 0 and 1), REAL double, NUMERIC and DECIMAL(p,s) decimal when the values fit exactly, TEXT string, BLOB binary. SQLite is loosely typed, so the stored values decide: an INTEGER column that holds `''` becomes a string, and the import result lists every such column with a value that shows why. **DATE, DATETIME, TIMESTAMP and TIME columns stay text**, as SQLite stores them: SQL written for them (`substr(d, 1, 4)`, `d LIKE '2020%'`) keeps working. Turn a column into a date with a column type override.
- **Views** and virtual tables are not imported (the catalog has tables, not views). They are listed as `skipped` with the reason and the view's definition, in the import result and in the Folders view.
- **Re-import.** When the file changes, `scan --apply` (or importing again) reads it again and writes a new version for each table whose data changed; the other tables of the file get none. A table that is gone from the file is shown as `missing`.
- **Several databases.** Each SQLite file in a folder is its own namespace. Two files with the same name give a name clash you choose a table name for.

Any file add-folder does not import is listed with a reason (an old-format spreadsheet, JSON, a compressed file, a `.db` that is not SQLite); files that are not data at all (a README, an image) are counted.

### Excel workbooks

Each sheet of an `.xlsx` or `.xlsm` workbook in an added folder is a table: `resink-catalog add-folder` makes one namespace, named after the workbook, with one table per sheet (`stock_list.stock`); a workbook with one sheet of data has one table named after the file (`sales_2026.sales_2026`, not `sheet1`). Workbooks in one folder whose names differ only by a period (`sales_2026-08.xlsx`, `sales_2026-09.xlsx`) are an export, as CSV files are: their sheets match by name, or by period when a sheet is named by its month (`Aug 2026` in one, `Sep 2026` in the next), then by columns, with the CSV rules (half of the columns, repeated records, Total rows), and each is appended to one table (`sales.sales`, or `sales.orders` and `sales.items` for workbooks of two sheets). A workbook of one sheet named like a CSV export in the same folder joins it when its columns match, and is kept apart with a note when they do not. A first month imported alone is asked to join when the second arrives. File names may name the month too, for CSV and Excel files: `sales Aug 2026.csv` and `sales Sep 2026.csv`, or `may_orders.csv` and `june_orders.csv`, are an export when their columns match. A month counts only as a word of its own (`mark.csv` and `marketing.csv` are no months); its year is the name's own, otherwise the year of the file's dates, otherwise unknown. A single file named by a month keeps its own name. A sheet with several Excel Tables has one table per Excel Table (member `Sheet/Table`); a sheet with one Excel Table stays the sheet, so pressing Format as Table does not change the data set. Hidden sheets, chart sheets, macro sheets, pivot tables, empty sheets and cover sheets (text only, at most one cell per row) are listed with why they are left out. Sheets whose names differ only by a period (`Aug 2026`, `Sep 2026`, `2026-10`, or the month alone: `Aug`, `Okt`, `févr`, `8月`; also `Q3`, `Week 32`, `KW 32`) and whose columns match are one table, as the files of an export are: each sheet is appended, and `_source_file` says which (`book.xlsx#Aug 2026`). Month names are known in English, German, French, Spanish, Italian, Dutch and Chinese. A month without its year takes the year from the workbook's name (`sales_2026.xlsx`), otherwise from the dates in the sheet where a rule needs the order of the months; otherwise its period is unknown, never guessed. When a month sheet was imported alone before the next one arrived, the join question is asked, as for files. A sheet renamed in Excel goes on in its table only when its rows prove it: at least half of the rows of the smaller sheet are in both, at least 3 different ones, not counting rows that another sheet of the workbook holds too (the Shipping line of every branch). Otherwise it asks, and it asks when two gone sheets both qualify. The note and the question say how many rows of the old sheet are not in the new one: they leave the table and stay in its earlier snapshot. A moved sheet changes nothing, and a removed one keeps its rows. A sheet that holds several tables is not read as one: the message names them (`A1:B4, D1:E2`) and says to make each an Excel Table. Formulas are never computed: the import reads the results Excel saved. Macros are never run, and links to other workbooks are never followed.

The cells are read as the same checks as a CSV file read them (title rows above the header, a Total row, subtotal rows between groups, dates written as text, number text, exact amounts), and what only a sheet knows is used first:

- **Numbers** are Excel's own: 15 significant digits, so `=0.1+0.2` is 0.3. A format with 2 digits after the point makes whole numbers an amount (10 shown as `10.00` is `decimal(18,2)`). A value with more digits than shown is stored as it is, never as shown; with more than 4 (a price times a tax rate) the column is a double, so its sum agrees with Excel's.
- **Dates** are dates, or timestamps when the format shows a time or a value has one; never decided by one month's values. A date column that later meets times becomes a timestamp with every value unchanged, in either order of import.
- **Durations** (`[h]:mm`) keep the text as shown (`27:30`), with an added column `<name> (seconds)`.
- **Percentages** are stored as fractions (5% is 0.05). **Codes** in a format of zeros (`00000`) keep their leading zeros, as text. Numbers of 16 or more digits are noted: Excel kept only 15 of them.
- **Two currencies** in one column add a column `<name> (currency)`.
- **Errors:** `#N/A` in a column of text or dates is left empty, with a note. Any other error, or `#N/A` among numbers, makes the sheet wait: leave them empty, or keep the codes as text.
- **Merged cells:** a merged number stays in the first row, as Excel stores and adds it up once; a merged label (text or a date) fills its rows, in its own column only. A header in two rows, under cells merged across columns (`Customer` over `Name` and `City`), asks whether the names keep their group (`Customer Name`) or are the lower row's; when the lower row alone repeats a name, the groups are kept, with a note.
- **Hidden rows and columns** are imported, with a note. A subtotal that adds up only the rows shown (Excel's SUBTOTAL over filtered rows) is still recognised.
- A formula without a saved result (a file written by a program and never opened in Excel) stops its own sheet only: open the file in Excel or LibreOffice and save it.

Before anything is read, the workbook is checked: a file protected by a password, a file still being saved, a file that would unpack to more than 1 GB (or one part to more than 200 MB), and XML an Excel file never contains are refused with one sentence each. A sheet whose cells do not match what the file says it holds is refused, never read in part. When Excel has the workbook open (its lock file `~$book.xlsx` is beside it), the last saved version is imported, with a note. A sheet that did not change is not written again. `.xls`, `.xlsb`, `.ods` and Numbers files are listed with how to save them as `.xlsx` (a Numbers document stored as a folder on a Mac is one file, never looked into). `resink-catalog import book.xlsx` (or choosing or dropping the file in the app) imports the workbook alone, all of its sheets, with the names, skipped sheets and questions its folder would give; its neighbours are not taken in, but when the files of its name pattern are already an export (last month was imported), it goes into the export. When its folder is added later, or was added before, each sheet stays one source.

### Let your AI look at your data (MCP)

```bash
claude mcp add resink-catalog -- resink-catalog mcp      # Claude Code; Codex: see agent_kit/README.md
resink-catalog agent-kit install --claude --codex        # skills: data-interview, table-tidy-up
```

Nine tools: `list_tables`, `describe_table`, `sample_table`, `query_sql` (one read-only `SELECT`; everything else is refused; `as_of` reads an earlier version, by the ids `describe_table` lists), `list_sources`, `list_saved_queries`, `get_saved_query`, `add_tags`, `write_note`. When a file's rows are missing from a data set a result read, `query_sql`, `describe_table` and `list_tables` say so in `not_complete`, and the AI is told to name the file before it gives a total. The AI cannot import, change or delete anything. Its tags and notes are stored with their author (`ai` or `user`), shown in the app on each data set's **Notes (N)** tab marked “Written by AI”, and you can delete any of them there. Transports: `resink-catalog mcp` on stdio, and `/mcp` on the local server behind the access token (`Authorization: Bearer <token>`). Tables are `namespace.table`; single-file imports go to the namespace `main`, so `main.t` or just `t`. `query_sql` also takes a `namespace`, the default for table names written without one.

`scripts/check_claude_code.sh` checks, by hand, that real Claude Code attaches (add `--ask` for a short real conversation). It is not part of the test run.

### Back up and restore

```bash
resink-catalog backup ~/backups/catalog-2026-11-14      # a new or empty directory outside the catalog's own
resink-catalog restore ~/backups/catalog-2026-11-14 [--replace]
```

`backup` takes the catalog's write lock (imports, REST commits and snapshot expiry wait for it), copies `catalog.db` with SQLite's online backup API, then copies exactly the files the catalog references (every snapshot's metadata, manifests and data files; leftovers of an interrupted import are skipped), and writes `manifest.json` with a SHA-256 per file last, so a directory without it is not a backup. The access token and push credentials are never included. `restore` first checks the manifest (only relative paths under `warehouse/`, no symbolic links, no duplicates) and every checksum, stages a full copy inside the catalog directory, and only then swaps it in with renames; if anything fails it renames the old catalog back. With `--replace` an existing `catalog.db` (and its `-wal`/`-shm` files) and `warehouse/` are moved into a new `.restore-replaced-*` directory inside the catalog directory (a fresh name every time), never deleted. Before it moves anything, restore writes a journal; if the process is killed or the machine loses power half-way, the next start of any command, `serve` or `mcp` finishes or undoes the swap before it opens the catalog. Each step is made durable (fsync of the staged files, of both directories around every rename, then the journal marker) before the next one starts, and a journal is only removed after its recovery completed. It refuses while any process has the catalog open (a running `serve` or `mcp`): stop them first. (The app's **Restore** pauses its own server for the restore.)

A backup can be restored into any folder, on this or another computer (another user name, drive or system): Iceberg metadata records absolute paths, so restore rewrites them in the staged copy (the backup itself is only read), then counts every snapshot of every table before and after the swap and puts the old state back if they differ.

### Cleanup of interrupted imports

An import that is killed part-way leaves data files nothing references. `resink-catalog cleanup [--min-age-hours N] [--dry-run]` removes them, and `serve` does the same when it starts and nobody else has the catalog open. Cleanup takes the same exclusive lock as `restore`: while any process (a server, an MCP session, an import) has the catalog open it refuses, so it can never delete a file an import is about to commit, whatever the file's age, and `--min-age-hours 0` is safe. The age limit (default 24 hours) only protects data files that an external REST client wrote before the server restarted and commits afterwards.

### Push to Resink cloud

Resink Cloud is an invitation-only preview: free during the preview, with fixed limits of 5 GB stored and 1 GB received a day. The command line follows the same rules as **Send to cloud…** in the app: it sends the current version of a data set, whole, after a review, and an earlier version cannot be chosen.

```sh
resink-catalog invitation https://…    # first: the address from your invitation (https only)
resink-catalog login                   # opens the browser; pick the cloud workspace there
resink-catalog push shop.orders        # review, then "Send? [y/N]"; sends the current version
resink-catalog logout                  # revokes this computer's sign-in and deletes the local tokens
```

Without an invitation, `login`, `logout` and `push` print "This app has no cloud invitation. Add the invited address with: resink-catalog invitation https://…" and connect nowhere. `resink-catalog invitation` alone prints the address, and `--remove` removes it (sign out first).

`push` prints the review first, in the sentences the app shows, except the first: "Check what will be sent. Nothing is sent before you say yes." (with `--yes`, "Check what will be sent."), one line per data set (its version, rows, size and name in the cloud, or "Already in the cloud: nothing to send."), "A copy goes to the cloud. Later changes are not sent unless you send again.", the destination, the limits ("This uses …", "Storage: … of 5 GB used.", "Sent today: … of 1 GB."), a "Not complete" line for a data set that misses a file's rows (it does not stop the send), "Free during the preview." and "This is a preview. It can be offline at times. Do not send confidential data." Then it asks `Send? [y/N]`; `--yes` sends without asking, and without a terminal nothing is sent unless `--yes` is given. It sends the version it reviewed, even when a newer one appears meanwhile. Only the files the cloud does not hold yet are uploaded, and the versions in between stay on this computer. Each data set sent gets a receipt: its name in the cloud, the version here, when it was saved in the cloud ("Saved in the cloud"), rows, size and a query that runs as it is. The last line is "Sent.", "Partly sent: 1 of 2 data sets." (with which were sent and which not), "Not sent." or "Already in the cloud: nothing was sent.". When the connection breaks while the cloud saves, the data set's line is "We do not know yet whether the cloud saved shop.orders. Run the same command again to check; it sends nothing if the cloud has it." and the last line names it under "Not known yet: shop.orders.". Running it again is the check: if the cloud saved the version, the review says it is already there; if it is still saving, the same send is waited for, without sending a file again; if it never arrived, the version is sent. While the cloud is in maintenance (its nightly backup, one to two minutes), a send waits and goes through; when it lasts longer, the result is "Not sent: the cloud is in maintenance right now. Send again in a few minutes. Nothing changed in the cloud." The exit code is 0 only when every data set was sent or already in the cloud. An interrupted send (closed laptop, lost network, killed process) resumes when you run it again, and parts already sent are not sent twice. Tables with delete files (for example after a DuckDB `DELETE`), partitioning, non-Parquet files or Iceberg format version 3 are refused before anything is sent. `--to NAMESPACE.NAME` names one data set in the cloud and `--workspace ID` chooses the workspace; `login` takes `--accounts-url` and `--push-url` (default `RESINK_ACCOUNTS_URL` and `RESINK_PUSH_URL`, else the invited address), `--workspace` and `--no-browser`, and `logout --local` deletes only the local tokens.

In cloud SQL the workspace is the schema, so the local namespace becomes part of the table name: `shop.orders` is `shop__orders` in the workspace, while tables in `main` (the default here) or `default` keep their bare name, so `main.orders` is `orders`. The review and the receipt print the cloud name. Because `main.x` and `default.x` would both be `x`, the review stops at the second one and asks you to choose another name for it with `--to`; nothing is sent before every data set has a free name.

#### Push credentials

The push client stores its device tokens in the macOS Keychain or the Windows Credential Manager, chosen explicitly (not whatever backend the `keyring` package happens to select). Linux has no such store, so there they go in a file `~/.config/resink-catalog/credentials.json` with mode 0600 in a 0700 directory (`RESINK_CATALOG_CREDENTIALS_DIR` overrides the directory), with a warning logged once. If the native store cannot be used on macOS, the client refuses unless you set `RESINK_CATALOG_ALLOW_PLAINTEXT_CREDENTIALS=1` to use that file; on Windows it always refuses. Two commands refreshing at the same time take turns (a lock file in the same directory), so a refresh token is never used twice. Cloud addresses must be `https://` (plain `http://` only to `127.0.0.1` or `localhost`). What is not secret (device id, workspaces, cloud addresses) is in `device.json` in the same directory. The invited address is in `invitation.json` there too. Tokens are never written to `catalog.db`, and `backup` does not copy them; `catalog.db` keeps only `push_state`, a cache of what was last pushed. The local access token (`~/.resink-catalog/token`) is a different thing: it only protects your own local server.

### Import your files

```bash
uv run resink-catalog import sales.csv --table sales.monthly   # one file -> one Iceberg table
uv run resink-catalog add-folder ~/exports                      # propose: finds files, groups repeated exports, imports nothing
uv run resink-catalog import ~/exports                          # apply the proposal after you looked at it
uv run resink-catalog scan [--apply]                            # re-check sources; --apply re-imports changed ones
uv run resink-catalog questions                                 # the files that wait for your answer
uv run resink-catalog answer FILE CHOICE                        # answer one; the file (and the files waiting with it) import
```

#### Files that wait for an answer

The importer imports what is ready; a file it is unsure about **waits** with the status `waiting` and a question, and it never imports a guess silently. The files around it still import. When the data itself proves the answer, it acts and says so in a note on the import. The notes of each file's last import are kept in the catalog: a data set's page shows them under **From the last import**, above its tabs, and the table details in the API return them as `last_import_notes` (`source_id`, `file`, `at`, `notes`).

- **Dates like `08/01/2026`** when every day and month in the column is 12 or less. A column whose own values prove the order (a day over 12) is read that way. Otherwise proof is looked for: your earlier answer, the other files of the same repeated export (one with `28/09/2026` shows day first), then another date column of the same file. Without proof, or when proofs disagree, the file asks, showing one value read both ways: `day_first`, `month_first`, or `text` (keep the column as text).
- **Title lines above the table** (`Stock count – 31 Oct 2026,,,` in a list saved from a spreadsheet). A later row is taken as the header when every line above it is clearly not data (empty, a single filled cell, or at most a quarter of the cells filled), its cells are distinct text, and the rows below it have its width and hold numbers or dates in at least one column. The lines left out are quoted in a note, and the Total check then works on the table. When the rows below are text only, so the first line could be the header too, the file asks: `below` or `first`. A file whose first line is its header reads as before.
- **A last row labelled `Total`** (or `Totals`, `Grand total`, `Sum`) in its first filled cell, with only numbers besides. When every number equals the sum of the rows above (`$1,234.50` and `($45.00)` are understood for this check), the row is left out and a note says so; the file is read without it, so a date column it made text gets its type. When the numbers do not match or cannot be checked, the file asks: `drop` or `keep`. That answer holds for that file as it is now only: a total that does not add up may mean a cut-off file, so each one is asked. A row with anything else in it (a name, an e-mail address) is data and is never dropped, also when a customer or product is called Total.
- **Numbers written for people** (`$1,234.50`, `($45.00)`, `1.240,63`, `12,00 €`, `1 234,50`, a trailing minus). A text column becomes numbers (exact amounts, see below) only when every filled value fits one format, with a note naming the format and the currency sign removed. A column that mixes formats, mixes in a word (`n/a`), or holds two currencies (`$` and `€`) stays text, with a note naming an example: amounts in two currencies are never added up as one number. `1,234` and `1.234` can be read two ways: the column's own values decide (`12,5` has a decimal comma), then the other files of the export, then the file's other number columns; otherwise the file asks (`point`, `comma` or `text`, no choice recommended), and the answer holds for the export. The computer's language settings are never used. Codes are never converted: an id-like column name (`SKU`, `Postcode`, `Phone`, `Order number`), a leading zero (`00412`), a phone number (`+44 20 ...`). A column that is already text in the table a file goes into stays text, with a note saying how to get numbers (drop the table and import again): its type does not change and the import does not fail.
- **A date order answer is remembered** for the file and the later files of its export (same folder, same name pattern: `sales_2026-10.csv`, `sales_2026-11.csv`). When a later file proves the other order, the earlier answer is replaced and every file read with it is read again, with a note; the same when an order taken from another file turns out wrong (then the file asks again if the files disagree). To change an answer yourself: `resink-catalog answer FILE day_first` (with `--column` if several); `text` stays `text` for the export, also when a later file proves an order, so the column keeps one type.
- **Records repeated across the files of an export** (an order in two monthly Shopify exports). A key column is recognised by its id-like name (`Name` with values like `#1138`, `Id`, `Order ID`, ...) and its data (never empty, never a date or money column, not constant, its rows together). Copies that are identical, or differ only in status, refund, fulfilment, payment or cancel fields or an update time, are kept once, with a note: the copy with the latest update time, or from the file whose name states the latest period (`2026-10` after `2026-09`; digits alone, like `bank_1234`, are not a period). Any other difference, a different number of lines, or nothing proving which copy is newer, asks (`mine`, `theirs`, `both`), with no choice recommended. An answer holds for the records shown, in that file: `both` keeps every copy of those records only, and every other repeat is still kept once, also next month. Only the new or changed file waits; the table keeps its last good content. A column that only the data suggests as a key asks first; answering `none` switches the check off for the export, every later overlapping import says so in a note, and `resink-catalog answer FILE recheck` (or "Check repeats again" in Folders) switches it back on.
- **Rows without a key** (bank statements): the unit is a day both files cover (from the first to the last date of each file). When the rows on those days are the same, with their counts, they are kept once: two identical real payments on one day stay two. A file exported partway through its last day is recognised when both file names state a period (`2026-10`, `2026-11`), the older file has rows on that day and every one of them is in the newer file: the newer copy is kept, with a note, and no row is lost. Any other difference (one more payment, a pending row that changed, an empty day) asks `mine`, `theirs` or `both` (every row of those days, in that file only), with no choice recommended. When no overlapping day with rows is equal, it also offers `accounts`: the files are different accounts, remembered for the export; every later overlapping import says in a note that repeats are not checked, and `resink-catalog answer FILE recheck` (or "Check repeats again" in Folders) checks them again.
- **Times with a UTC offset** (`2026-10-01T23:30:00-04:00`, Shopify's `2026-08-31 21:15:53 -0400`). The column keeps the clock as written in the file, as a timestamp: grouping by `Created at` per day, month or hour gives the shop's own days, so a sale at 23:30 New York time is a sale of that day. The exact moment goes into a column added beside it, `Created at (UTC)` (a timestamp with time zone, shown in UTC whatever your computer's time zone): use it for order, durations and comparing shops (the repeated hour when summer time ends sorts right there). `+00:00` is an offset like any other, so a London shop gets the same two columns in January and in July; only a column where every value ends in `Z` stays one moment column. The note names the offsets; offsets that are not one place's summer and winter time say "times from more than one time zone; each day is the day where the sale was written down", without a question. A column where only some values carry an offset stays text, with a note: the moment of the others is unknown. The added column is the import's, not the file's: files are matched without it, repeated records are compared without it, and a renamed column's moment follows the table's name (a file that already has a `Created at (UTC)` gets `Created at (UTC, added)`, with a note). Times in UTC going into a table with both columns fill both, with a note that they are not the shop's time. A table made earlier, whose column holds moments (from times in UTC), keeps them there and gets `Created at (local)` for the clock as written (its older rows get their UTC clock); a column that is text in its table stays text, with a note. The table's schema says what each added column holds.
- **Files of an export whose columns differ** never get a table of their own silently. Names that differ only in case or spaces are the same column, with a note. New columns are added (the other files' rows have them empty), with a note. A file of the export that lacks a column of its table is imported with that column empty for its rows, with a note. A file that replaces its data set (one file imported again, not a month of an export) and no longer has a column the data set holds values in waits and asks before anything is imported ("orders.csv no longer has the column amount_usd, which shop.orders has.", with the answers "Keep the data set as it is" and "Import it; amount_usd will be empty for these rows"); until it is answered, the data set keeps its last good version, and the answer holds for that content of the file only. A missing key, or the date column that days are compared by, asks. A file with fewer than half of the export's columns gets its own table, with a note that says why.
- **Amounts are exact.** A number column where at least one value has a fraction, none more than 4 digits after the point and none an exponent (`12.50`, `7.25`, `10`, `$1,234.50`) is stored as a decimal: the scale is the most digits after the point in the files of the export imported together, at least 2, the precision 18 or more when the values need it (at most 38), with a note. Whole numbers stay whole numbers. A column with 5 or more digits after the point, in this file or in another of its export, stays an approximate number (a double), as before. A sum of amounts is exact (`sum("Total") = 10.30` is true); an average or a division gives a double. Into a column that is a decimal in the table, `1E-3` is its exact value 0.001; a value that no decimal of at most 38 digits holds makes the file wait (`own_table`), and is never rounded into the table. A file that cannot be read a second time as written says in a note that its amounts are approximate numbers. A table that holds doubles from an earlier version keeps them, with a note on each import saying how to get exact amounts (drop the table and import again). In query results (HTTP API, MCP, web UI), a decimal comes as text (`"19.99"`), so it stays exact, and every result names the type of each column (`types`: `long`, `double`, `decimal(18,2)`, `string`, ...); a whole decimal, such as a sum of whole numbers, comes as a number.
- **A column changes its type only when every value in it stays exactly the same.** A column with no value in any row of its table (`Cancelled at` when the export's first file has no cancelled order) is text only by default and is no proof that the column is text: the first file that brings values gives it their type. Whole numbers become decimals when a later file has cents (an August of whole amounts, a September with `7.25`), and a decimal gets more digits after the point, or in all (at most 38), when a later file needs them. Each comes with a note; values are never rounded. So the order the files are imported in does not change the table. A larger precision changes the column in place; any other change replaces the column in its place, with its values converted exactly. The cloud accepts only the first after a data set was sent, so for a table that was sent: an empty text column stays text, with a note, and a file that needs another change waits and asks: `own_table` (a table of its own) or `local_only` (keep the table on this computer only from now on: its copy in the cloud stays as it was when last sent and is no longer updated, and sending it again is refused). A first send is the current version only, so a change the cloud refuses never blocks it: to send such a table again, send it under a new name (`resink-catalog push TABLE --to NAMESPACE.NAME`), which makes a new copy in the cloud, updated as usual from then on. The column change and its rows are one commit: a catalog stopped half way keeps the table as it was.
- **Renamed columns** (`Payee` became `Counterparty`) are recognised only by proof: on the records the file shares with the table (by key, or by whole overlapping days for rows without a key), the old and the new column hold the same values, on at least 3 records with at least 3 different values, with the same type, one to one. The file's column is then stored under the table's name, so saved queries keep working, and the note keeps the file's own name (`column Counterparty of bank_2026-11.csv is stored as Payee`). Position, type and a similar name are only hints: without proof the file asks (`rename`, `different`, or `own_table`), with no choice recommended. A proven or answered rename is remembered for the export, and a month back on the old name needs nothing. When later shared records contradict a remembered rename, or a file has both names, it asks again. `resink-catalog answer FILE recheck_columns` (or "Check columns again" in Folders) forgets it and reads the export's files again.
- **Separate tables made by an older version** for a month of an export (a renamed column, or the export's first month on its own) are offered to join the export's table, with one question per export: `join` or `separate`. A joined table is never dropped for you: it stays, marked "no longer updated since ...; its files now go to ...", in the table view, in `resink-catalog tables` and in the table list for AI tools.
- **A copy saved beside its original** (`orders_2026-10_corrected.csv`, `orders (1).csv`, `orders-copy.csv`) joins its export when the columns match. The same rows are kept once; different rows ask whether the copy replaces the original (`replace` or `both`). A corrected table imported before this stays where it is.
- **Tables built before repeats were recognised** ask once before the first change that would remove repeated rows (`remove`, or `keep` every row as before).
- **A record would vanish** when a file no longer holds it and its other copies are in files that are gone: that asks too (`remove` or `keep`).
- Removing repeats rewrites data files (copy-on-write) and never writes delete files, so the table can still be pushed. Earlier versions of a table stay queryable in its history until the table is dropped: snapshots are never expired, and `cleanup` only removes files no snapshot references.
- **Where it shows:** `import`, `add-folder`, `scan` and `questions` print the question and the command for each answer; the JSON output has `status: "waiting"` (or `outcome: "waiting"`) and a `question` object (`kind`, `column`, `text`, `examples`, `choices`, `recommended`, `why`). The web UI shows it in Folders, with a button for each choice. The MCP tool `list_sources` shows it to your AI, which cannot answer it.
- **Exit codes:** `0` all imported, `1` an error, `2` a usage error, `3` nothing failed but some files wait for an answer.

- Re-importing a file whose content (SHA-256) did not change adds no version: the app says "Already up to date" and no longer marks it as changed. Changed content adds exactly one version (a replacement is one version, though Iceberg writes it as two snapshots), and earlier versions stay queryable, read only. A file put back to the content its data set holds after a failed import is "Already up to date" too.
- Files whose names differ only by digits or dates and whose columns match (`daily_2026-10-01.csv`, `daily_2026-10-02.csv`) go into one table with a `_source_file` column; re-importing one file replaces only its rows.
- CSV: encoding (UTF-8, BOM, UTF-16, Windows-1252), delimiter, quoting and header are detected; numbers written for people become numbers (see above); an empty trailing column is dropped. Unreadable files are reported with a reason and nothing is half-imported.
- **A result says when a file is missing from it.** Above a query result, and above a data set's **Rows** and **Data profile**, an amber line names a file whose rows are not in a data set the result read: "Not complete: orders.csv could not be imported, so its rows are not in shop.orders." (or "waits for your answer", "has changed since it was imported", "is not imported yet"; with several files, ", and 2 more."), with **Open in Folders** (or **Answer the question**). A file left aside on purpose, or answered "Keep the data set as it is", does not count, a query of an earlier version shows no line, and **Download CSV** is unchanged.
- Tables are unpartitioned, Parquet, with no delete files, so they can be pushed to Resink cloud (push protocol v0).

### Use it from Python

```python
from resink_catalog import Catalog

cat = Catalog()  # ~/.resink-catalog, or Catalog("/some/dir")
cat.write_table("shop.orders", dataframe)  # mode="append" to add rows
cat.read_table("shop.orders")  # pandas DataFrame
cat.query("select count(*) from shop.orders")  # read-only SQL over all tables (DuckDB)
```

### HTTP APIs (all need the token)

| Route | Purpose |
| --- | --- |
| `/iceberg/v1/...` | Iceberg REST catalog: config, namespaces, tables (list, create, load, commit, drop, rename). No views, no multi-table transactions, no scan planning. Point PyIceberg at `http://127.0.0.1:8765/iceberg` with `token=<token>`. |
| `GET /api/v1/tables`, `GET /api/v1/tables/{name}` | tables, schema, snapshots |
| `POST /api/v1/query` `{"sql", "limit"}` | read-only SQL; anything but one `SELECT` is refused with 400. The result has `columns`, `types` (the type of each column), `rows` and `truncated`; a decimal comes as text (`"19.99"`) |
| `GET /api/v1/sources`, `POST /api/v1/roots`, `POST /api/v1/sources/import`, `POST /api/v1/sources/scan` | the same as the CLI |
| `GET /api/v1/questions`, `POST /api/v1/sources/{id}/answer` `{"choice"}` | the files that wait for an answer; answering imports them |

### Reproduce the checks

```bash
uv sync
uv run pytest                              # all tests, offline
uv run pytest -s tests/test_sample_set.py  # prints the import success rate on the 50-file sample
uv run python tests/samples.py /tmp/sample # writes the 50 sample files, to try add-folder by hand
scripts/build_ui.sh                        # web: npm ci, Vitest, production build into the package
(cd web && npx playwright test)            # end-to-end smoke test against `serve`, drives the installed Chrome
scripts/check_dist.sh                     # builds the sdist and wheel, checks both contain the UI and the agent kit, and serves from an installed wheel
RESINK_CATALOG_REAL_DATA=/path/to/sqlite-files uv run pytest -s tests/test_real_data.py   # opt-in, real data
```

The Playwright test uses the Chrome already on the machine (`channel: "chrome"`), so nothing is downloaded; use `E2E_CHANNEL=chromium npx playwright install chromium` for a managed browser. It needs no network after `npm ci` (D10).

#### DuckDB

DuckDB can read and write the catalog through its `iceberg` extension. The token goes in a secret, and the authorization type must be `oauth2` (`none` sends no token and is refused with 401, as it should):

```sql
INSTALL httpfs; INSTALL iceberg;            -- once; DuckDB downloads them, so it needs the network that one time
LOAD httpfs; LOAD iceberg;
CREATE SECRET (TYPE iceberg, TOKEN '<your access token>');
ATTACH 'local' AS ice (TYPE iceberg, ENDPOINT 'http://127.0.0.1:8765/iceberg', AUTHORIZATION_TYPE 'oauth2');
SELECT * FROM ice.shop.orders;
INSERT INTO ice.shop.orders VALUES (4, 'd');
```

Caveat: DuckDB `DELETE` and `UPDATE` write Iceberg delete files. They read back correctly everywhere, but push v0 refuses tables that have delete files, and `GET /api/v1/tables/{name}` reports `push_ready: false` with the blocker. Rewrite the table with the Python API or re-import the source to make it pushable again.

The DuckDB tests skip themselves unless both extensions are already installed (D10: the test run never downloads anything). The release CI installs them first (`scripts/install_duckdb_extensions.py`) and sets `RESINK_CATALOG_REQUIRE_DUCKDB_EXTENSIONS=1`, which turns that skip into a failure. `uv run python scripts/duckdb_rest_probe.py [--install]` prints what works.

### Develop

```bash
uv sync
uv run pytest        # runs fully offline, no remote resources
uv run ruff check . && uv run ruff format --check .
```

### License

Apache-2.0, see `LICENSE`. Licences of everything we depend on: `THIRD_PARTY_LICENSES.md` (permissive only; a test keeps it current). Contributions: `CONTRIBUTING.md`.

### Table names in SQL

A table is `namespace.table`. A name written without a namespace is looked up like this:
- With a **default namespace** (the `namespace` field of `POST /api/v1/query`, the `namespace` argument of the MCP tool `query_sql`, the selector in the web UI, or a leading `USE ns;` in the SQL), in that namespace only.
- Without one: in `main` if it has the table, otherwise the one table of that name in the whole catalog. If several namespaces have it, the query is refused and the choices are listed.

Only the tables a query names are read; a name inside a string, an alias or a CTE does not load anything.
