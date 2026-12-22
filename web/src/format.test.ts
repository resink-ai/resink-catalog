import { describe, expect, it } from "vitest";
import { fileName } from "./format";

describe("fileName", () => {
  it("takes the last part of a POSIX or a Windows source path", () => {
    expect(fileName("/home/me/exports/orders.csv")).toBe("orders.csv");
    expect(fileName("C:\\Users\\me\\exports\\orders.csv")).toBe("orders.csv");
    expect(fileName("orders.csv")).toBe("orders.csv");
  });
});
