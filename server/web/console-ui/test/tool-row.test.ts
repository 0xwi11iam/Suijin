import { describe, expect, it } from "vitest";
import { toolRowTitle } from "../src/console/tool-row";

describe("toolRowTitle", () => {
  // Operator ruling, 2026-12-03: NO VERB PREFIXES — the row names the call itself;
  // status is a suffix, never a replacement. (The pre-ruling expectations — "Used
  // CRT.sh", "Executed Terminal" — were the bug this suite carried for three days.)
  it("names the terminal what it is", () => {
    expect(toolRowTitle({ name: "execute_terminal", arguments: "{}", result: "ok" }, {})).toBe("execute_terminal");
  });
  it("uses the curated label the backend serves", () => {
    expect(toolRowTitle({ name: "crtsh", arguments: "{}", result: "ok" }, { crtsh: "CRT.sh" })).toBe("CRT.sh");
    expect(toolRowTitle({ name: "gobuster_dir", arguments: "{}", result: "ok" }, { gobuster_dir: "Gobuster" })).toBe("Gobuster");
  });
  it("falls back to the raw name until labels arrive", () => {
    expect(toolRowTitle({ name: "crtsh", arguments: "{}", result: "ok" }, {})).toBe("crtsh");
  });
  it("pack tools drop their action suffix in the fallback", () => {
    expect(toolRowTitle({ name: "nmap_scan", arguments: "{}", result: "ok" }, {})).toBe("nmap");
    expect(toolRowTitle({ name: "nikto_scan", arguments: "{}", result: "ok" }, {})).toBe("nikto");
    expect(toolRowTitle({ name: "gobuster_dir", arguments: "{}", result: "ok" }, {})).toBe("gobuster");
  });
  it("status is a suffix on the name, never a replacement", () => {
    expect(toolRowTitle({ name: "crtsh", arguments: "{}", result: undefined, isRunning: true }, { crtsh: "CRT.sh" })).toBe("CRT.sh");
    expect(toolRowTitle({ name: "crtsh", arguments: "{}", result: "boom", status: "Error" }, { crtsh: "CRT.sh" })).toBe("CRT.sh — failed");
    expect(toolRowTitle({ name: "crtsh", arguments: "{}", result: "", status: "Stopped" }, { crtsh: "CRT.sh" })).toBe("CRT.sh — stopped");
  });
  it("file tools name the call like everything else", () => {
    expect(toolRowTitle({ name: "read_file", arguments: "{}", result: "x" }, {})).toBe("read_file");
    expect(toolRowTitle({ name: "write_file", arguments: "{}", result: "x" }, {})).toBe("write_file");
    expect(toolRowTitle({ name: "catalog_exploit", arguments: "{}", result: "x" }, {})).toBe("catalog_exploit");
  });
});
