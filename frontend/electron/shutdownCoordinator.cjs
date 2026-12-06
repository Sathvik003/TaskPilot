'use strict';
/**
 * Quit flow for the TaskPilot desktop app (Phase 1D-1).
 *
 * Rules:
 * - Never stop the backend while a file operation, scan, conversion, execution or
 *   rollback job is running, or while ANY client has a file-changing request in progress
 *   (the backend counts those itself; this window's own requests are counted here too).
 * - Shutdown is a drain: the backend refuses new file-changing requests, finishes what is
 *   running, then exits. Nothing is cancelled because of a timeout.
 * - If activity cannot be confirmed, say so plainly and keep the backend running. The only
 *   way to stop it then is an explicitly confirmed emergency stop.
 * - A plain "stop now" is offered only when the backend has CONFIRMED that nothing is
 *   running and it is merely slow to exit.
 * - A backend that TaskPilot did not start is never stopped.
 *
 * The `ui` object is supplied by main.cjs (native dialogs) or by tests:
 *   ui.askActiveWork({ activeJobs, activeRequests, kinds, inflight }) -> 'wait' | 'cancel'
 *   ui.unverifiedBeforeShutdown()                    -> 'keep-open' | 'retry' | 'emergency'
 *   ui.unverifiedDuringShutdown()                    -> 'wait' | 'emergency'
 *   ui.confirmEmergencyStop()                        -> true | false  (second, explicit step)
 *   ui.confirmStopIdleBackend()                      -> 'stop' | 'wait'
 *   ui.shutdownNotAccepted()                         (optional) backend kept running normally
 *   ui.notifyWaiting(activity | null)                (optional)
 */

const sleepDefault = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const MAX_SHUTDOWN_RESENDS = 3;

const isBusy = (activity, inflight = 0) => activity.activeJobs > 0 || activity.activeRequests > 0 || inflight > 0;

async function waitUntilIdle({ supervisor, requestTracker, pollMs, sleep }) {
  for (;;) {
    await sleep(pollMs);
    const activity = await supervisor.getActivity();
    if (!supervisor.owned) return 'gone';
    if (!activity.confirmed) return 'unconfirmed';
    const inflight = requestTracker ? requestTracker.count() : 0;
    if (!isBusy(activity, inflight)) return 'idle';
  }
}

async function emergencyStop(supervisor, ui) {
  if (!(await ui.confirmEmergencyStop())) return false;
  await supervisor.forceKill();
  return true;
}

/**
 * Returns 'quit' when it is safe to exit the app now, or 'cancel' to keep it open.
 */
async function runQuitFlow({
  supervisor,
  requestTracker = null,
  ui,
  pollMs = 2000,
  shutdownTimeoutMs = 20_000,
  sleep = sleepDefault,
}) {
  const notify = (activity) => {
    if (ui.notifyWaiting) ui.notifyWaiting(activity);
  };

  // A backend we did not start (or one that already stopped) keeps running on its own.
  if (!supervisor.owned) return 'quit';

  // 1. Before asking the backend to stop: is anything running?
  for (;;) {
    const activity = await supervisor.getActivity();
    if (!supervisor.owned) return 'quit';
    const inflight = requestTracker ? requestTracker.count() : 0;

    if (!activity.confirmed) {
      const choice = await ui.unverifiedBeforeShutdown();
      if (choice === 'retry') continue;
      if (choice === 'emergency') {
        if (await emergencyStop(supervisor, ui)) return 'quit';
        continue;
      }
      return 'cancel'; // keep TaskPilot (and the backend) running
    }
    if (isBusy(activity, inflight)) {
      const choice = await ui.askActiveWork({
        activeJobs: activity.activeJobs,
        activeRequests: activity.activeRequests,
        kinds: activity.kinds,
        inflight,
      });
      if (choice !== 'wait') return 'cancel';
      notify({ ...activity, inflight });
      const outcome = await waitUntilIdle({ supervisor, requestTracker, pollMs, sleep });
      notify(null);
      if (outcome === 'gone') return 'quit';
      continue; // re-check (including the unconfirmed case) right before stopping
    }
    break;
  }

  // 2. Drain and stop. Work that started after the check above is finished by the
  //    backend before it exits; new file-changing requests are refused from now on.
  let result = await supervisor.requestShutdown({ timeoutMs: shutdownTimeoutMs });
  let resends = 0;
  for (;;) {
    if (result.exited || !supervisor.owned) return 'quit';

    const activity = await supervisor.getActivity();
    if (!supervisor.owned) return 'quit';

    if (activity.confirmed && activity.state === 'running' && resends < MAX_SHUTDOWN_RESENDS) {
      // The shutdown request was not received; ask again.
      resends += 1;
      result = await supervisor.requestShutdown({ timeoutMs: shutdownTimeoutMs });
      continue;
    }
    if (activity.confirmed && activity.state === 'running') {
      // It keeps running normally and does not accept the shutdown: keeping TaskPilot open
      // is the safe outcome.
      await supervisor.cancelShutdown();
      if (ui.shutdownNotAccepted) await ui.shutdownNotAccepted();
      return 'cancel';
    }

    if (activity.confirmed && isBusy(activity)) {
      // Work is finishing: never interrupt it. Keep waiting for the backend to exit.
      notify(activity);
      await supervisor.waitForExit(shutdownTimeoutMs);
      notify(null);
      result = { exited: !supervisor.owned };
      continue;
    }

    if (activity.confirmed) {
      // Confirmed: nothing is running; the backend is only slow to exit.
      const choice = await ui.confirmStopIdleBackend();
      if (choice === 'stop') {
        await supervisor.forceKill();
        return 'quit';
      }
      await supervisor.waitForExit(shutdownTimeoutMs);
      result = { exited: !supervisor.owned };
      continue;
    }

    // Activity cannot be confirmed: keep the backend running unless the user explicitly
    // confirms an emergency stop.
    const choice = await ui.unverifiedDuringShutdown();
    if (choice === 'emergency' && (await emergencyStop(supervisor, ui))) return 'quit';
    await supervisor.waitForExit(shutdownTimeoutMs);
    result = { exited: !supervisor.owned };
  }
}

module.exports = { runQuitFlow };
