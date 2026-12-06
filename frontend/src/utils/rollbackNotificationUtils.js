/**
 * Pure frontend helpers for identifying and filtering active/resumable
 * rollback notifications without modifying underlying backend job or session data.
 */

export function getRollbackJobNotificationId(job) {
  if (!job?.job_id) return null;
  return `rollback-job:${job.job_id}`;
}

export function getRollbackResultNotificationId(rollbackResult) {
  if (!rollbackResult) return null;
  const key = rollbackResult._job?.job_id || rollbackResult.session_id || 'latest';
  return `rollback-result:${key}`;
}

export function isResumableOrActiveRollbackJob(job) {
  if (!job || job.job_type !== 'ROLLBACK') return false;
  if (job.status === 'RUNNING') return true;
  return Boolean(
    job.can_resume &&
      ['INTERRUPTED', 'PARTIALLY_COMPLETED', 'PARTIALLY_ROLLED_BACK', 'FAILED'].includes(
        job.status,
      ),
  );
}

/**
 * Computes visible (non-dismissed) rollback job notifications and summary result banner
 * across [activeExecJob, ...executionJobsList] using deduplicated stable IDs.
 */
export function getVisibleRollbackNotifications({
  activeExecJob = null,
  executionJobsList = [],
  rollbackResult = null,
  dismissedRollbackIds = [],
}) {
  const dismissedSet = new Set(dismissedRollbackIds);
  const byJobId = new Map();

  if (isResumableOrActiveRollbackJob(activeExecJob)) {
    byJobId.set(activeExecJob.job_id, activeExecJob);
  }

  for (const job of executionJobsList) {
    if (isResumableOrActiveRollbackJob(job) && !byJobId.has(job.job_id)) {
      byJobId.set(job.job_id, job);
    }
  }

  const allRollbackJobs = Array.from(byJobId.values());
  const rollbackJobNotifications = allRollbackJobs.filter((job) => {
    const id = getRollbackJobNotificationId(job);
    return id && !dismissedSet.has(id);
  });

  // Avoid showing duplicate summary card when the exact same job is represented as an active/partial job card
  const representedJobIds = new Set(allRollbackJobs.map((j) => j.job_id));
  let visibleRollbackResult = null;
  if (rollbackResult) {
    const resultJobId = rollbackResult._job?.job_id;
    const isDuplicateOfJobCard = Boolean(resultJobId && representedJobIds.has(resultJobId));
    const resultNotifId = getRollbackResultNotificationId(rollbackResult);
    if (!isDuplicateOfJobCard && resultNotifId && !dismissedSet.has(resultNotifId)) {
      visibleRollbackResult = rollbackResult;
    }
  }

  return {
    rollbackJobNotifications,
    visibleRollbackResult,
  };
}
