import { useState } from 'react';
import { useTranslation } from 'react-i18next';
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
  const { t, i18n } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      console.error('Interrupted transfer action failed:', err);
      setError(err instanceof Error ? err.message : t('interrupted.failed'));
    } finally {
      setBusy(false);
    }
  }

  const progress =
    job.total_messages > 0
      ? t('interrupted.progress', {
          done: job.transferred_count.toLocaleString(i18n.language),
          total: job.total_messages.toLocaleString(i18n.language),
        })
      : t('interrupted.nothingYet');

  return (
    <div className="alert alert-warning mb-4 flex flex-col items-stretch gap-2 sm:flex-row sm:items-center" role="status">
      <div className="flex-1">
        <p className="font-semibold">{t('interrupted.title')}</p>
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
          {t('interrupted.discard')}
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
          {t('interrupted.continue')}
        </button>
      </div>
    </div>
  );
}
