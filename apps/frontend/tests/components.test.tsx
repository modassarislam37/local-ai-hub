import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StatusBadge, toneFor } from "@/components/ui/badge";
import { Switch } from "@/components/ui/form";
import { Dialog } from "@/components/ui/misc";

afterEach(cleanup);

describe("components", () => {
  it("maps statuses to tones", () => {
    expect(toneFor("completed")).toBe("ok");
    expect(toneFor("awaiting_approval")).toBe("warn");
    expect(toneFor("denied")).toBe("bad");
    expect(toneFor("something-new")).toBe("neutral");
  });
  it("renders status labels readably", () => {
    render(<StatusBadge status="awaiting_approval" />);
    expect(screen.getByText("awaiting approval")).toBeTruthy();
  });
  it("switch toggles", () => {
    const onChange = vi.fn();
    render(<Switch checked={false} onChange={onChange} label="Enabled" />);
    fireEvent.click(screen.getByRole("switch", { name: "Enabled" }));
    expect(onChange).toHaveBeenCalledWith(true);
  });
  it("dialog closes on Escape", () => {
    const onClose = vi.fn();
    render(<Dialog open title="Test" onClose={onClose}>body</Dialog>);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});
