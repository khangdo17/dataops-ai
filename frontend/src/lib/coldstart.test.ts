import { describe, expect, it, vi } from "vitest";
import { waitForService } from "./coldstart";

function clock() {
  let t = 0;
  return {
    now: () => t,
    sleep: vi.fn(async (ms: number) => {
      t += ms;
    }),
  };
}

describe("waitForService", () => {
  it("returns true immediately when healthy", async () => {
    const c = clock();
    const ping = vi.fn().mockResolvedValue(true);
    expect(await waitForService({ ping, ...c })).toBe(true);
    expect(c.sleep).not.toHaveBeenCalled();
  });

  it("backs off exponentially (capped) until healthy", async () => {
    const c = clock();
    const ping = vi
      .fn()
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(true);
    expect(await waitForService({ ping, ...c })).toBe(true);
    expect(c.sleep.mock.calls.map((x) => x[0])).toEqual([1000, 2000, 4000, 8000, 10000]);
  });

  it("gives up once the budget is exhausted", async () => {
    const c = clock();
    const ping = vi.fn().mockResolvedValue(false);
    expect(await waitForService({ ping, ...c, maxMs: 120_000 })).toBe(false);
    expect(c.now()).toBeLessThanOrEqual(120_000);
    expect(c.now()).toBeGreaterThan(100_000);
  });

  it("stops when asked to", async () => {
    const c = clock();
    const ping = vi.fn().mockResolvedValue(false);
    let stop = false;
    const p = waitForService({
      ping: async () => {
        stop = true;
        return false;
      },
      ...c,
      shouldStop: () => stop,
    });
    expect(await p).toBe(false);
    expect(ping).not.toHaveBeenCalled();
  });
});
