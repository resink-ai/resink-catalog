import { describe, expect, it } from "vitest";
import { bookLines, fileName } from "./format";

describe("fileName", () => {
  it("takes the last part of a POSIX or a Windows source path", () => {
    expect(fileName("/home/me/exports/orders.csv")).toBe("orders.csv");
    expect(fileName("C:\\Users\\me\\exports\\orders.csv")).toBe("orders.csv");
    expect(fileName("orders.csv")).toBe("orders.csv");
  });
});

describe("bookLines", () => {
  const r = (path: string, member: string, outcome: string) => ({ source_id: 1, path, member, table: "a.b", outcome, rows: null, error: null });
  it("says for each workbook or database what became of its sheets or tables, and nothing for a single file", () => {
    expect(bookLines([r("/d/one.csv", "", "created")])).toEqual([]);
    expect(bookLines([r("/d/b.xlsx", "S", "created")])).toEqual([]);
    expect(
      bookLines([r("/d/b.xlsx", "A", "created"), r("/d/b.xlsx", "B", "waiting"), r("/d/b.xlsx", "C", "created"), r("/d/s.sqlite", "t", "unchanged"), r("/d/s.sqlite", "v", "skipped")]),
    ).toEqual(["b.xlsx: 2 sheets imported, 1 sheet waits for your answer", "s.sqlite: 1 table imported, 1 table left aside"]);
  });
});
