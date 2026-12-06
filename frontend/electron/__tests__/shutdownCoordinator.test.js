// @vitest-environment node
/** Quit flow: never stop the backend while work is running; never mislead when unsure. */
import { describe, expect, it, vi } from 'vitest';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { runQuitFlow } = require('../shutdownCoordinator.cjs');

const act = (over = {}) => ({ confirmed: true, activeJobs: 0, activeRequests: 0, kinds: [], state: 'running', ...over });
const idle = act();
const busyJob = act({ activeJobs: 1, kinds: ['execution'] });
const busyRequest = act({ activeRequests: 1 }); // e.g. a rollback POST from a browser tab
const unknown = { confirmed: false, activeJobs: null, activeRequests: null, kinds: [], state: 'unknown' };
const draining = (over = {}) => act({ state: 'draining', ...over });

/**
 * Scripted fake supervisor. Each list is consumed one entry per call; the last entry repeats.
 */
function fakeSupervisor({ activity = [idle], shutdown = [{ exited: true, acknowledged: true }], waitExits = [], cancel = true } = {}) {
  const take = (list, fallback) => (list.length > 1 ? list.shift() : list.length ? list[0] : fallback);
  const sup = {
    owned: true,
    calls: [],
    async getActivity() {
      sup.calls.push('getActivity');
      return take(activity, idle);
    },
    async requestShutdown() {
      sup.calls.push('requestShutdown');
      const r = take(shutdown, { exited: true, acknowledged: true });
      if (r.exited) sup.owned = false;
      return r;
    },
    async waitForExit() {
      sup.calls.push('waitForExit');
      const exits = waitExits.length ? waitExits.shift() : false;
      if (exits) sup.owned = false;
      return exits;
    },
    async cancelShutdown() {
      sup.calls.push('cancelShutdown');
      return cancel;
    },
    async forceKill() {
      sup.calls.push('forceKill');
      sup.owned = false;
      return true;
    },
  };
  return sup;
}

const ui = (overrides = {}) => ({
  askActiveWork: vi.fn(async () => 'cancel'),
  unverifiedBeforeShutdown: vi.fn(async () => 'keep-open'),
  unverifiedDuringShutdown: vi.fn(async () => 'wait'),
  confirmEmergencyStop: vi.fn(async () => false),
  confirmStopIdleBackend: vi.fn(async () => 'wait'),
  shutdownNotAccepted: vi.fn(async () => {}),
  notifyWaiting: vi.fn(),
  ...overrides,
});

const sleep = async () => {};

describe('runQuitFlow: before shutdown', () => {
  it('quits immediately when the backend is not ours (external or stopped)', async () => {
    const sup = fakeSupervisor();
    sup.owned = false;
    expect(await runQuitFlow({ supervisor: sup, ui: ui(), sleep })).toBe('quit');
    expect(sup.calls).toEqual([]);
  });

  it('stops an idle backend gracefully without asking', async () => {
    const sup = fakeSupervisor();
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(sup.calls).toEqual(['getActivity', 'requestShutdown']);
    for (const fn of Object.values(u)) if (fn !== u.notifyWaiting) expect(fn).not.toHaveBeenCalled();
  });

  it('keeps the app open when a job is running and the user cancels', async () => {
    const sup = fakeSupervisor({ activity: [busyJob] });
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('cancel');
    expect(u.askActiveWork).toHaveBeenCalledWith({ activeJobs: 1, activeRequests: 0, kinds: ['execution'], inflight: 0 });
    expect(sup.calls).not.toContain('requestShutdown');
  });

  it('treats a file-changing request from another client as active work', async () => {
    const sup = fakeSupervisor({ activity: [busyRequest] });
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('cancel');
    expect(u.askActiveWork).toHaveBeenCalledWith({ activeJobs: 0, activeRequests: 1, kinds: [], inflight: 0 });
    expect(sup.calls).not.toContain('requestShutdown');
  });

  it("treats this window's in-flight request as active work", async () => {
    const sup = fakeSupervisor();
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, requestTracker: { count: () => 1 }, ui: u, sleep })).toBe('cancel');
    expect(u.askActiveWork).toHaveBeenCalledWith({ activeJobs: 0, activeRequests: 0, kinds: [], inflight: 1 });
  });

  it('waits for running work to finish before stopping when the user chooses to wait', async () => {
    const sup = fakeSupervisor({ activity: [busyJob, busyRequest, busyJob, idle] });
    const u = ui({ askActiveWork: vi.fn(async () => 'wait') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    // 1 check + 3 polls until idle + 1 final re-check, then the drain.
    expect(sup.calls).toEqual(['getActivity', 'getActivity', 'getActivity', 'getActivity', 'getActivity', 'requestShutdown']);
    expect(u.notifyWaiting).toHaveBeenCalledWith(expect.objectContaining({ activeJobs: 1 }));
    expect(u.notifyWaiting).toHaveBeenLastCalledWith(null);
    expect(sup.calls).not.toContain('forceKill');
  });

  it('when status becomes unverifiable while waiting, explains it instead of stopping', async () => {
    const sup = fakeSupervisor({ activity: [busyJob, unknown] });
    const u = ui({ askActiveWork: vi.fn(async () => 'wait') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('cancel');
    expect(u.unverifiedBeforeShutdown).toHaveBeenCalled();
    expect(sup.calls).not.toContain('requestShutdown');
    expect(sup.calls).not.toContain('forceKill');
  });
});

describe('runQuitFlow: unverifiable status', () => {
  it('keeps the backend running by default and never offers a plain force stop', async () => {
    const sup = fakeSupervisor({ activity: [unknown] });
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('cancel');
    expect(u.unverifiedBeforeShutdown).toHaveBeenCalledOnce();
    expect(u.confirmStopIdleBackend).not.toHaveBeenCalled();
    expect(sup.calls).toEqual(['getActivity']);
  });

  it('"Check again" re-checks and continues normally once status is confirmed', async () => {
    const sup = fakeSupervisor({ activity: [unknown, idle] });
    const u = ui({ unverifiedBeforeShutdown: vi.fn(async () => 'retry') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(sup.calls).toEqual(['getActivity', 'getActivity', 'requestShutdown']);
  });

  it('an emergency stop needs a second explicit confirmation', async () => {
    const declined = fakeSupervisor({ activity: [unknown] });
    let first = true;
    const u1 = ui({
      unverifiedBeforeShutdown: vi.fn(async () => (first ? ((first = false), 'emergency') : 'keep-open')),
      confirmEmergencyStop: vi.fn(async () => false),
    });
    expect(await runQuitFlow({ supervisor: declined, ui: u1, sleep })).toBe('cancel');
    expect(u1.confirmEmergencyStop).toHaveBeenCalledOnce();
    expect(declined.calls).not.toContain('forceKill');

    const confirmed = fakeSupervisor({ activity: [unknown] });
    const u2 = ui({ unverifiedBeforeShutdown: vi.fn(async () => 'emergency'), confirmEmergencyStop: vi.fn(async () => true) });
    expect(await runQuitFlow({ supervisor: confirmed, ui: u2, sleep })).toBe('quit');
    expect(confirmed.calls).toEqual(['getActivity', 'forceKill']);
  });

  it('during the drain, an unverifiable backend is left running unless the emergency stop is confirmed', async () => {
    const sup = fakeSupervisor({
      activity: [idle, unknown],
      shutdown: [{ exited: false, acknowledged: true }],
      waitExits: [false, true],
    });
    const u = ui({ unverifiedDuringShutdown: vi.fn(async () => 'wait') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(u.unverifiedDuringShutdown).toHaveBeenCalledTimes(2);
    expect(u.confirmStopIdleBackend).not.toHaveBeenCalled();
    expect(sup.calls).not.toContain('forceKill');
  });

  it('during the drain, a confirmed emergency stop is the only way to stop an unverifiable backend', async () => {
    const sup = fakeSupervisor({ activity: [idle, unknown], shutdown: [{ exited: false, acknowledged: false }] });
    const u = ui({ unverifiedDuringShutdown: vi.fn(async () => 'emergency'), confirmEmergencyStop: vi.fn(async () => true) });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(u.confirmEmergencyStop).toHaveBeenCalledOnce();
    expect(sup.calls.at(-1)).toBe('forceKill');
  });
});

describe('runQuitFlow: draining', () => {
  it('a request that started just before the drain is waited for, never interrupted (shutdown race)', async () => {
    const sup = fakeSupervisor({
      activity: [idle, draining({ activeRequests: 1 }), draining({ activeRequests: 1 })],
      shutdown: [{ exited: false, acknowledged: true }],
      waitExits: [false, true],
    });
    const u = ui({ confirmStopIdleBackend: vi.fn(async () => 'stop') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(u.confirmStopIdleBackend).not.toHaveBeenCalled();
    expect(u.unverifiedDuringShutdown).not.toHaveBeenCalled();
    expect(sup.calls).not.toContain('forceKill');
    expect(sup.calls.filter((c) => c === 'waitForExit')).toHaveLength(2);
    expect(u.notifyWaiting).toHaveBeenCalledWith(expect.objectContaining({ activeRequests: 1 }));
  });

  it('a long-running job keeps the backend alive as long as it runs', async () => {
    const sup = fakeSupervisor({
      activity: [idle, draining({ activeJobs: 1, kinds: ['rollback'] })],
      shutdown: [{ exited: false, acknowledged: true }],
      waitExits: [false, false, false, false, true],
    });
    const u = ui({ confirmStopIdleBackend: vi.fn(async () => 'stop') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(sup.calls.filter((c) => c === 'waitForExit')).toHaveLength(5);
    expect(sup.calls).not.toContain('forceKill');
    expect(u.confirmStopIdleBackend).not.toHaveBeenCalled();
  });

  it('offers "stop now" only when the backend confirmed it is idle and merely slow to exit', async () => {
    const sup = fakeSupervisor({ activity: [idle, draining()], shutdown: [{ exited: false, acknowledged: true }] });
    const u = ui({ confirmStopIdleBackend: vi.fn(async () => 'stop') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(u.confirmStopIdleBackend).toHaveBeenCalledOnce();
    expect(sup.calls.at(-1)).toBe('forceKill');
  });

  it('keeps waiting when the user declines to stop an idle backend', async () => {
    const sup = fakeSupervisor({ activity: [idle, act({ state: 'stopping' })], shutdown: [{ exited: false, acknowledged: true }], waitExits: [true] });
    const u = ui({ confirmStopIdleBackend: vi.fn(async () => 'wait') });
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('quit');
    expect(sup.calls).not.toContain('forceKill');
  });

  it('re-sends an unacknowledged shutdown while the backend still reports running', async () => {
    const sup = fakeSupervisor({
      activity: [idle, idle],
      shutdown: [{ exited: false, acknowledged: false }, { exited: true, acknowledged: true }],
    });
    expect(await runQuitFlow({ supervisor: sup, ui: ui(), sleep })).toBe('quit');
    expect(sup.calls.filter((c) => c === 'requestShutdown')).toHaveLength(2);
  });

  it('stays open (safely) if the backend keeps running and never accepts the shutdown', async () => {
    const sup = fakeSupervisor({ activity: [idle], shutdown: [{ exited: false, acknowledged: false }] });
    const u = ui();
    expect(await runQuitFlow({ supervisor: sup, ui: u, sleep })).toBe('cancel');
    expect(sup.calls.filter((c) => c === 'requestShutdown')).toHaveLength(4);
    expect(sup.calls).toContain('cancelShutdown');
    expect(u.shutdownNotAccepted).toHaveBeenCalledOnce();
    expect(sup.calls).not.toContain('forceKill');
  });
});
