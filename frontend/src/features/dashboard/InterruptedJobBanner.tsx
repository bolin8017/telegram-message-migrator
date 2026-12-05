import { useState } from 'react';
import { continueInterruptedJob, discardInterruptedJob } from '../../api/transfer';
import type { InterruptedJob } from '../../types/api';

interface Props {
  job: InterruptedJob;
  /** The job runs again under a new id. */
  onContinued: (jobId: string) => void;
  onDiscarded: () => void;
}

/**
 * Offered when the server restarted while a transfer was running. Continuing
 * starts a new job with the same settings; what was already transferred is
 * skipped.
 */
export default function InterruptedJobBanner({ job, onContinued, onDiscarded }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      console.error('Interrupted transfer action failed:', err);
      setError(err instanceof Error ? err.message : 'The request failed.');
    } finally {
      setBusy(false);
    }
  }

  const progress =
    job.total_messages > 0
      ? `${job.transferred_count.toLocaleString()} of ${job.total_messages.toLocaleString()} messages had been transferred. Continue sends only the rest.`
      : 'It had not transferred anything yet.';

  return (
    <div className="alert alert-warning mb-4 flex flex-col items-stretch gap-2 sm:flex-row sm:items-center" role="status">
      <div className="flex-1">
        <p className="font-semibold">A transfer was interrupted by a server restart</p>
        <p className="text-sm">{progress}</p>
        {error && <p className="text-sm font-medium">{error}</p>}
      </div>
      <div className="flex gap-2 justify-end">
        <button
          type="button"
          className="btn btn-sm"
          disabled={busy}
          onClick={() =>
            run(async () => {
              await discardInterruptedJob(job.job_id);
              onDiscarded();
            })
          }
        >
          Discard
        </button>
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={busy}
          onClick={() =>
            run(async () => {
              const { job_id } = await continueInterruptedJob(job.job_id);
              onContinued(job_id);
            })
          }
        >
          Continue
        </button>
      </div>
    </div>
  );
}
