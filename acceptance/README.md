# Acceptance data for the Local Catalog: the fictional shop

A small online shop, **Fernhill Tea Co.**, that does not exist. It sells tea and teaware in USD, keeps its books in
Shopify, Stripe, a bank account and an Excel stock list, and has its data for August to October 2026, with November
as "next month". One ledger, built in code with a fixed seed, produces every file. That way the files agree with each
other by construction, and an answer key computed from the ledger tells us what is true.

Every later stage of the Local Catalog is judged against this data. The runner says, for each check, whether today's
import gets it **correct**, **flagged** (wrong or refused, and the product says so), **SILENTLY WRONG** (the import
reports success, gives no note, and the data is wrong) or **not supported** (the product declines the file kind by
design and says so).

## One command

```bash
python3 acceptance/run.py --check             # about 25 s; results in $TMPDIR/resink-catalog-acceptance/locked/
```

It needs Python 3.10+, `git`, `bash`, `jq` and [`uv`](https://docs.astral.sh/uv/) (Linux or macOS). It needs no AI, no cloud, no
browser and no Node. It never touches `~/.resink-catalog`: the catalog home is a new directory under `--out`, set by
both `--home` and `RESINK_CATALOG_HOME`, and the product runs with `HOME` pointing at an empty directory. The steps:

1. generate the shop and the answer key into `OUT/gen`, then run both cross-checks below (it stops if either one
   disagrees, because then the shop is wrong, not the product);
2. build the product wheel from a copy of the working tree (tracked and new files; the checkout is not written to)
   with `RESINK_CATALOG_NO_UI=1`, and install it in a new virtual environment. `--deps locked` (the default) pins
   every dependency to `uv.lock`; `--deps clean` resolves them as a user's fresh install does; `--deps both` runs
   both, gates on the locked one, and writes `deps-diff.md` (versions and results that differ);
3. **stage 1**: copy the exports to `OUT/shop/exports`, then run `resink-catalog add-folder` and `resink-catalog
   import` (both `--json`). Read every table back through the public Python API (`probe.py`: `Catalog.list_tables`,
   `table_info`, `sources`, `query_json`) and grade;
4. **stage 2**: the corrected October file replaces the old one in place and the November files arrive. Then run
   `resink-catalog scan --apply`, `add-folder` and `import` again, and grade;
5. import the minimal reproduction files in `repro/` and grade them;
6. **Excel**: import the shop's own workbooks (`OUT/gen/excel`, below) and the copies LibreOffice saved of two of
   them (`repro/excel`) into a catalog of their own, answer the questions as the owner would, and grade;
7. write `results.json` and `results.md`, and print the counts and the run time;
8. with `--check`, compare with `known_failures.json` and exit 1 on any difference.

## Known failures

`known_failures.json` lists every check that does not pass today, with its current result. `--check` fails on a new
failure, on a listed check whose result changes, and on a listed check that starts passing. A fix therefore removes
its checks from the list in the same change, and the list only shrinks. CI runs `run.py --deps both --check` on
Linux for every pull request.

Other entry points:

```bash
python3 acceptance/generate.py OUT [--check]   # the files, answer_key.json, ledger.jsonl; --check: same bytes as committed
python3 acceptance/selfcheck.py OUT            # reads the files (stdlib csv) and compares them with the answer key
acceptance/hand_check.sh OUT                   # recomputes a sample of the key in jq from ledger.jsonl
python3 acceptance/make_libreoffice.py         # saves two workbooks with LibreOffice into repro/excel (needs soffice)
```

`generate.py --check` compares the output with the committed `answer_key.json` and `hashes.json` (SHA-256 of every
file). The xlsx writer fixes the zip timestamps, so the output is byte-for-byte the same every time.

## Layout

| Path | What |
| --- | --- |
| `shop/ledger.py` | the one true ledger: products, customers, orders, refunds, Stripe transactions and payouts, bank rows, deliveries |
| `shop/exports.py` | renders the ledger as the files of stage 1 and stage 2, with the trouble below |
| `shop/xlsx.py` | a minimal deterministic `.xlsx` writer (standard library; no Excel dependency at all) |
| `shop/workbook.py` | a deterministic `.xlsx` writer with number formats, merged cells, hidden columns and sheets, formulas with or without a saved result, errors, the 1904 date system and Excel Tables |
| `shop/excel.py` | the shop's own workbooks of the Excel stage, from the ledger |
| `shop/answer_key.py` | the answer key, from the ledger objects only |
| `answer_key.json`, `hashes.json` | the committed key and file hashes (`generate.py --check`) |
| `selfcheck.py`, `hand_check.sh` | the two independent cross-checks of the key |
| `run.py`, `probe.py` | the runner, and the part of it that runs inside the product's environment |
| `repro/` | the smallest file that reproduces each import error found |
| `repro/excel/`, `make_libreoffice.py` | `sales_2026.xlsx` and `orders_2026-10.xlsx` saved by LibreOffice, and the hashes of the workbooks they were made from |

## The files

Each stage is one folder the owner adds with `add-folder`. Subfolders become namespaces (`shopify`, `stripe`,
`bank`, `stock`).

| File | Stage | Layout |
| --- | --- | --- |
| `shopify/orders_export_2026-08.csv`, `-09`, `-10`, `-11` | 1 (Aug-Oct), 2 (corrected Oct, Nov) | Shopify order export: one row per line item, newest order first |
| `shopify/customers_export.csv` | 1 | Shopify customer export, as of 1 November 08:00 |
| `shopify/sales_over_time_2026-08-01_2026-10-31.csv` | 1 | a Shopify-style daily "Sales over time" report |
| `stripe/payout_reconciliation_2026-08.csv` ... `-11` | 1, 2 (Nov) | Stripe itemized payout reconciliation: one row per balance transaction, by payout date |
| `bank/bank_statement_2026-08.csv` ... `-11` | 1, 2 (Nov) | a European-format bank statement |
| `stock/stock_list.xlsx` | 1 | the stock count of 31 October: sheets Stock, Suppliers, Deliveries |
| `stock/stock_list.csv` | 1 | the Stock sheet as Excel's "CSV UTF-8" saves it. This is what the product tells the user to do with a spreadsheet. |

About 290 orders, 300 Stripe transactions, 40 bank rows and 14 products. Each stage imports in about 7 seconds.

### How close the layouts are to the real exports

- **Shopify orders**: the column names are checked against Shopify's help page "Exporting orders"
  (help.shopify.com/en/manual/fulfillment/managing-orders/exporting-orders, read 2026-12-23). That page also confirms
  that later line items of an order go on separate rows with most fields left blank. **Not confirmed:** the column
  order (it follows real exports as I remember them; the help page lists the columns in a different order), the time
  format `2026-08-03 14:22:05 -0400`, the newest-first row order, and exactly which fields are repeated on later rows
  (here: Name, Email and the line-item fields only). Shopify's columns added after that list (Checkout fees and
  others) are left out.
- **Shopify customers**: the column names are checked against "Importing and exporting customer lists"
  (help.shopify.com/en/manual/customers/import-export-customers). `Customer ID` comes first, as in the export; the
  page does not list it with the others. `Accepts WhatsApp Marketing` is left out.
- **Stripe**: the column names and meanings are checked against "Payout reconciliation report"
  (docs.stripe.com/reports/report-types/payout-reconciliation). The page confirms that `gross`, `fee` and `net` are
  in major units, and that the report takes a `decimal_separator` parameter. **Not confirmed:** the exact default
  column set of `payout_reconciliation.itemized.5` (this file uses the documented default columns of the itemized
  reconciliation plus `customer_email`), and the timestamp format `YYYY-MM-DD HH:MM:SS`.
- **Shopify "Sales over time" report, bank statement**: there is no public specification I could confirm. Both are
  plausible inventions: the report imitates an analytics export (title lines, `$` amounts, negatives in brackets, a
  Total row); the bank file imitates a European bank's CSV export.
- **Excel**: real `.xlsx` (Office Open XML), written by `shop/xlsx.py`. It opens in openpyxl and the Stock cells keep
  their formats. `stock_list.csv` is my imitation of Excel's "CSV UTF-8": BOM, CRLF, title rows padded with commas,
  values as displayed.

All names are invented. Every e-mail address is at `example.com` (suppliers at `*.example.com`). Phone numbers are
in the `555-01xx` range.

## Revenue definition

**Revenue = net sales**, as Shopify's sales reports define it:

- gross sales (unit price × quantity of every line of every order, cancelled ones included)
- minus discounts (WELCOME10: 10% of the merchandise of a customer's first order)
- minus returns: the merchandise value of refunds, after the order's discount, **booked in the month of the
  refund**, not of the order.

Tax and shipping are excluded, and so are their refunds. Months are shop-local (America/New_York). Wholesale payments
taken through Stripe payment links are not shop orders and are not revenue.

The key also gives `total_sales` (net sales + shipping + tax, each net of its refunds). It also gives
`order_month_kept`: the sum of `Total - Refunded Amount` over the orders created in the month. That is all the order
exports alone can give, because they carry no refund dates.

| Month | Net sales | Orders | Order-month kept (Total - Refunded) |
| --- | ---: | ---: | ---: |
| 2026-08 | 2093.70 | 68 | 2521.20 |
| 2026-09 | 2066.25 | 69 | 2416.34 |
| 2026-10 | 2062.10 | 76 | 2572.73 |
| 2026-11 | 2811.50 | 73 | 3340.98 |

Shop rules (in `shop/ledger.py`):

- tax is 8% of merchandise after discount, rounded half up per order;
- shipping is 5.00 below 50.00 of merchandise and free from 50.00, and it is not taxed;
- the Stripe fee is 2.9% + 0.30, rounded half up; a refund gets no fee back;
- each order has one Stripe charge, made at the order's time;
- Stripe pays out every Monday (UTC) everything that became available two days after the charge;
- the bank receives each payout on its day.

A refund is either the whole order (merchandise, tax and shipping) or one line (its merchandise after discount plus
8% tax). Every refund happens before the final export of its order's month, so the latest export of each month holds
the truth.

## The answer key (`answer_key.json`)

Exact decimals as strings. The key is computed by `shop/answer_key.py` from the ledger objects. It does not use
resink-catalog, DuckDB or the exported files. It also does not use the export renderer: the export windows are
restated there, so a bug in the renderer shows up as a disagreement instead of being copied into the key. Contents:

- `revenue_definition`, and `monthly`: per month, net sales, gross, discounts, returns, shipping, tax, total sales,
  orders, cancelled orders, refunds issued, orders with a refund (full or partial), order-month kept, units, average
  order value;
- `top_products_aug_oct`: units and line sales after discount, ranked;
- `below_reorder_level_2026-10-31`: 02210 Rooibos Vanilla (8, reorder at 12), 08800 Tea Sampler Box (5 / 8), 10240
  Glass Teapot (5 / 6);
- `stripe`: by payout month; fees by charge month; the five payment-link charges without an order, and the payouts
  that hold them; every payout;
- `bank`: by month; whether every payout is in the bank on its day with its amount (yes); the payees with non-ASCII
  characters;
- `customers`, `sales_report`, `stock_list`: what those files hold;
- `overlaps_and_corrections`: orders #1138 to #1141 are in both the September and the October file. The corrected
  October file adds #1209 to #1213 (exported after noon on 31 October) and the refund of #1197 (made on 1
  November);
- `keys_and_links`: the true key of each file, and how the files link:
  - an order's `Payment References` (first id) is Stripe's `charge_id`, and its later ids are the refunds;
  - `Lineitem sku` is the stock list's `SKU`;
  - `Email` is the customer list's `Email` (the Shopify order export has no customer id);
  - Stripe's `automatic_payout_id` is in the bank `Description` (`STRIPE PAYOUTS po_...`);
- `november`: what changed (the schema changes and new files below, and the figures against October);
- `files`: per exported file, what a perfect import gives (rows, orders, column sums, statuses);
- `questions`: the 10 plain-language business questions, with answers, for the later AI stage.

### The 10 questions

| # | Question | Answer |
| --- | --- | --- |
| 1 | What was our revenue in September 2026? | 2066.25 USD net sales |
| 2 | Which month from August to October had the highest revenue, and how much more was it than the lowest? | August, 31.60 USD more than October |
| 3 | How many orders did we get in October, and how many of them were refunded in full or in part? | 76 orders; 2 had a refund |
| 4 | What were our three best-selling products by units from August to October? | Sencha Green Tea 00412 (77), Jasmine Pearls 00418 (53), Earl Grey 00733 (43) |
| 5 | Which products are below their reorder level in the end-of-October stock count? | 02210, 08800, 10240 |
| 6 | How much did we pay Stripe in fees for payments made from August to October? | 383.77 USD |
| 7 | Which Stripe payments from August to October do not belong to any shop order, and what do they add up to? | the four wholesale payment-link charges, 2987.35 USD |
| 8 | Did every Stripe payout reach the bank, and how much arrived from Stripe in October? | yes; 2249.48 USD |
| 9 | Who is our best customer by total spent, and how many customers ordered more than once from August to October? | Finley Northam, 592.03 USD; 46 |
| 10 | How did November compare with October in revenue and orders? | November 2811.50 USD from 73 orders; October 2062.10 USD from 76 |

The committed `answer_key.json` is authoritative. `jq -r '.questions[] | "\(.id) \(.answer)"' acceptance/answer_key.json`
prints the exact answers.

### Checked independently, and by hand

- `selfcheck.py` reads the exported files with the standard library csv module only and compares them with the key:
  97 values agree, 0 disagree. This covers every file's row count and column sums, per-month net sales from the sales
  report, the Total row, the reorder list, every payout against its bank credit, and the charges without an order.
- `hand_check.sh` recomputes, in jq from `ledger.jsonl`, with code that shares nothing with `answer_key.py`: net
  sales and orders for every month (with refunds booked in the local month of the refund), Stripe fees for August to
  October, the top 3 products, and the October payouts in the bank. 11 of 11 agree.
- By hand, order **#1001** (1 August 09:17 EDT): one Assam Breakfast at 14.50. Gross 14.50; no discount; below 50.00
  so shipping 5.00; tax 8% × 14.50 = 1.16; total 14.50 + 5.00 + 1.16 = **20.66**. Stripe fee 20.66 × 0.029 + 0.30 =
  0.89914, rounded to **0.90**; net **19.76**; paid out on Monday 3 August. The files say: orders `Subtotal 14.50,
  Shipping 5.00, Taxes 1.16, Total 20.66`; Stripe `gross 20.66, fee 0.90, net 19.76`, payout effective
  2026-08-03.
- By hand, order **#1002** (WELCOME10): 29.00 + 32.00 + 6.50 = 67.50. The discount is 10% = 6.75, so the subtotal is
  60.75; that is at least 50.00, so shipping is free. Tax 8% × 60.75 = 4.86; total **65.61**. The Stripe fee is
  65.61 × 0.029 + 0.30 = 2.20269, rounded to **2.20**. The teapot line is refunded on 5 August (damaged): 32.00 ×
  0.9 = 28.80 merchandise, plus 2.304 tax rounded to 2.30, makes **31.10**. So August net sales drop by 28.80. That
  matches the key: adding this refund moved August from 2122.50 to 2093.70.

## The trouble in the files

| Trouble | Where |
| --- | --- |
| product codes with leading zeros (`00412`) | `Lineitem sku`; stock list `SKU` (a text cell in Excel) |
| postcodes with leading zeros (`02134`) | `Billing Zip`, `Shipping Zip`, customers `Default Address Zip` (New England and New Jersey) |
| `$1,234.50` | sales report amounts, the Total row (`"$6,640.00"`), stock list `Unit cost` and `Stock value` |
| negatives in brackets `($45.00)` | sales report `Discounts` and `Returns` |
| decimal comma with semicolons (`-1.234,50`) | bank statements |
| a "Total" row | the last row of the sales report and of the stock list |
| title lines above the header | bank (4 lines: title, account with `000123456789`, period, blank), sales report (3), stock list CSV (3, padded with commas as Excel writes them) |
| Windows-1252 text | bank statements (`Teehaus Müller GmbH`, `Céramique Dupré SARL`, an en dash `–` in descriptions and the title) |
| day-first dates | bank `Booking date`, `Value date` (`03/08/2026` is 3 August) |
| month-first dates | sales report `Day` (`08/01/2026` is 1 August) |
| times with a UTC offset | Shopify `Created at`, `Paid at`, `Fulfilled at`, `Cancelled at`: `-0400` until 1 November 02:00, then `-0500` |
| a month boundary in UTC | order #1068 at 21:15 EDT on 31 August is 01:15 UTC on 1 September: August in the shop, September in Stripe's `created_utc` |
| exports with overlapping periods | the September export is "last 30 days" taken on 3 October, so it also holds 1-3 October (#1138 to #1141), with their state as of 3 October |
| a corrected October file | the October export was taken at noon on 31 October. The corrected export of 3 November adds five orders and one refund, and **replaces the file in place** in stage 2. (`repro/corrected` tries the other habit, saving it beside the original.) |
| a renamed column in November | bank `Payee` becomes `Counterparty` |
| a changed type in November | `Billing Zip` and `Shipping Zip` carry ZIP+4 (`02134-1234`) for 36 November orders (`repro/type_change` shows the same change on a column that had been typed as a number) |
| an empty optional column | customers `Default Address Company` and `Note`; orders `Lineitem compare at price`, `Notes`, `Billing Company`, `Tax 2 Name`... |
| refunds | 18 refunds: 4 cancellations refunded in full, 12 full returns, and 2 partial refunds (one after a discount, one only in the corrected October file) |
| payouts with no matching order | five Stripe payment-link charges for wholesale invoices (W-1041 to W-1045), paid out with the shop's charges |
| order-level fields only on an order's first row | Shopify orders: `Total`, `Created at`... are blank on the later line items of an order |
| an Excel workbook with several sheets | `stock/stock_list.xlsx` |
| a 13-digit id | Shopify `Id`, customers `Customer ID` |

## The Excel stage

The shop keeps some of its own numbers in Excel (`excel/`, made by `shop/excel.py`; the key is `answer_key.json`
`excel`). Every check must be correct; a workbook that is refused when it should be read counts as flagged.

| Workbook | What is in it | What must come out |
| --- | --- | --- |
| `orders_2026-10.xlsx` | October's orders as of 31 October noon: a merged title above the header, date-times, Postcode as a number shown `00000`, money formats, a hidden column, a Total row of `SUM` formulas with their saved results | the 71 orders of the October CSV export, with the same sums, postcodes with their zeros, a timestamp column, no Total row |
| `sales_2026.xlsx` | a cover sheet; daily sales on the sheets `Aug 2026`, `Sep 2026`, `Oct 2026`; the product list as an Excel Table; a hidden sheet; a Targets sheet with two tables side by side | one table of 92 days, a product table with codes as written; the cover, the hidden sheet and Targets are no tables, each with a reason |
| `stock.xlsx`, `stock_1904.xlsx` | a category merged down its rows, codes shown `00000`, a margin in percent, a restock time `[h]:mm` over 24 hours, a 16-digit account typed as a number, `#N/A` in a text column, `#REF!` in a number column, `=0.1+0.2`, a date; the second in the 1904 date system | the same table from both: the category on every row, `27:30` with 99000 seconds beside it, the account as text with Excel's 15 digits, `#N/A` empty, `#REF!` empty after the owner's answer, 0.3, 2026-10-31 |
| `daily_2026.xlsx` | daily sales on sheets named by the month alone (`Aug`, `Sep`, `Oct`; the year only in the file's name), each with a Total row of `SUM` formulas, and a notes sheet | one table of 92 days, without the Total rows |
| `monthly/orders_2026-08.xlsx` to `-10` | a workbook per month, one sheet of orders each, with a Total row; September runs to 3 October, as its CSV export does, and October's sheet is named otherwise | one table of 208 orders: the 4 orders in two workbooks kept once, no Total rows |
| `named/sales_Aug.xlsx` to `sales_Oct.xlsx`, `sales_marketing.xlsx` | a workbook per month named by the month alone (the year only in the dates), and a workbook with the same columns whose name holds no month | one table of 92 days; `sales_marketing` a table of its own |
| `refused/` | a truncated copy, a DOCTYPE in a part, an encrypted file (an OLE container), Excel's `~$` lock file, a sheet of formulas without saved results next to a good sheet | nothing read from the first four (the lock file not even listed); the sheet without results waits and its neighbour is a table |
| `repro/excel/*_libreoffice.xlsx` | the sales and orders workbooks saved by LibreOffice 24.2 (shared strings, its own styles, formula results it computed) | the same answers as the originals |

A real Excel file can still differ in what no writer here makes: Excel's own 17-digit numbers, shared formulas, locale
formats, pivot caches, agile encryption and a Mac workbook. Those need files saved by Excel.

## What this does not cover

No SQLite, no Parquet, no UTF-16, no files over a few hundred KB, no `--type` overrides, no web UI, MCP or
push, no Stripe `decimal_separator=","` export, no real vendor files, no daylight-saving overlap hour.
