import { render, screen } from "@testing-library/react";
import { did, Versions } from "./Versions";

const versions = [
  { snapshot_id: "11", timestamp_ms: 1700000000000, operation: "append", added_records: 3, deleted_records: 0, total_records: 3 },
  { snapshot_id: "13", timestamp_ms: 1700000100000, operation: "overwrite", added_records: 4, deleted_records: 3, total_records: 4 },
];

test("a replacement is one line, numbered without gaps", () => {
  expect(did(versions[1])).toBe("Replaced: 3 rows, now 4");
  render(<Versions name="shop.orders" snapshots={versions} />);
  const lines = screen.getAllByRole("row").slice(1);
  expect(lines).toHaveLength(2);
  expect(lines[0]).toHaveTextContent("Replaced: 3 rows, now 4");
  expect(lines.map((r) => r.querySelectorAll("td")[1].textContent)).toEqual(["2", "1"]);
});
