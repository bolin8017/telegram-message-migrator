/**
 * The server keeps reporting its last job until a new one starts. Once the
 * user has seen a finished job's result and clicked "New Transfer", remember
 * that, so a page reload does not show the same result again.
 */
const KEY = 'tmm.dismissedJobId';

export function markJobDismissed(jobId: string | null): void {
  if (!jobId) return;
  try {
    localStorage.setItem(KEY, jobId);
  } catch (err) {
    console.error('Could not remember the dismissed job:', err);
  }
}

export function isJobDismissed(jobId: string): boolean {
  try {
    return localStorage.getItem(KEY) === jobId;
  } catch (err) {
    console.error('Could not read the dismissed job:', err);
    return false;
  }
}
