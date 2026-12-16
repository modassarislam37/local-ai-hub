import { describe, expect, it, vi } from "vitest";
import { parseSSE, qs, type ChatEvent } from "@/lib/api";
import { formatBytes, parseTs } from "@/lib/utils";

describe("parseSSE", () => {
  it("emits complete frames and keeps the remainder", () => {
    const events: ChatEvent[] = [];
    const rest = parseSSE('data: {"type":"token","content":"He"}\n\ndata: {"type":"token","content":"llo"}\n\ndata: {"ty', (e) => events.push(e));
    expect(events.map((e) => (e as { content: string }).content)).toEqual(["He", "llo"]);
    expect(rest).toBe('data: {"ty');
  });
  it("handles a frame split across chunks", () => {
    const fn = vi.fn();
    let buf = parseSSE('data: {"type":"tok', fn);
    buf = parseSSE(buf + 'en","content":"x"}\n\n', fn);
    expect(fn).toHaveBeenCalledWith({ type: "token", content: "x" });
    expect(buf).toBe("");
  });
});

describe("utils", () => {
  it("builds query strings skipping empty values", () => {
    expect(qs({ a: 1, b: "", c: null, d: "x y" })).toBe("?a=1&d=x+y");
    expect(qs({})).toBe("");
  });
  it("treats naive backend timestamps as UTC", () => {
    expect(parseTs("2026-01-01T00:00:00")?.toISOString()).toBe("2026-01-01T00:00:00.000Z");
  });
  it("formats bytes", () => {
    expect(formatBytes(2_000_000_000)).toBe("1.9 GB");
    expect(formatBytes(null)).toBe("—");
  });
});
