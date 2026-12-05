import { useEffect, useState } from 'react';
import TransferBuilder from '../features/dashboard/TransferBuilder';
import TransferProgress from '../features/dashboard/TransferProgress';
import LoadingSpinner from '../components/LoadingSpinner';
import { getTransferStatus } from '../api/transfer';
import { isJobDismissed } from '../features/dashboard/dismissedJob';
import { useTransferStore, type BackendProgress } from '../stores/transferStore';
import type { TransferStatus } from '../types/api';

const FINISHED: ReadonlySet<string> = new Set(['completed', 'failed', 'cancelled']);

export default function DashboardPage() {
  const status = useTransferStore((s) => s.status);
  const setJobId = useTransferStore((s) => s.setJobId);
  const setStatus = useTransferStore((s) => s.setStatus);
  const updateProgress = useTransferStore((s) => s.updateProgress);
  // A job started in this page view is already in the store; otherwise ask the
  // server once, because the job outlives the page (reload, new tab, restart
  // of the browser) and the store does not.
  const [checked, setChecked] = useState(status !== 'idle');

  useEffect(() => {
    if (checked) return;
    let ignore = false;
    getTransferStatus()
      .then((server) => {
        if (ignore) return;
        const jobId = server.job_id ?? '';
        const hasJob = jobId !== '' && server.status !== 'idle';
        const dismissed = FINISHED.has(server.status) && isJobDismissed(jobId);
        if (hasJob && !dismissed) {
          if (server.progress) updateProgress(server.progress as unknown as BackendProgress);
          setJobId(jobId);
          setStatus(server.status as TransferStatus);
        }
      })
      .catch((err) => {
        // No job state available (not logged in yet, network): start from the builder.
        console.error('Failed to read the current transfer status:', err);
      })
      .finally(() => {
        if (!ignore) setChecked(true);
      });
    return () => {
      ignore = true;
    };
  }, [checked, setJobId, setStatus, updateProgress]);

  if (!checked) {
    return <LoadingSpinner />;
  }

  return (
    <div className="p-4 max-w-5xl mx-auto">
      {status === 'idle' ? <TransferBuilder /> : <TransferProgress />}
    </div>
  );
}
