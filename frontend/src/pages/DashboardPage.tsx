import { useCallback, useEffect, useState } from 'react';
import TransferBuilder from '../features/dashboard/TransferBuilder';
import TransferProgress from '../features/dashboard/TransferProgress';
import QueueProgress from '../features/dashboard/QueueProgress';
import LoadingSpinner from '../components/LoadingSpinner';
import { getQueue, getTransferStatus } from '../api/transfer';
import { isJobDismissed } from '../features/dashboard/dismissedJob';
import { useTransferStore, type BackendProgress } from '../stores/transferStore';
import InterruptedJobBanner from '../features/dashboard/InterruptedJobBanner';
import type { InterruptedJob, TransferQueue, TransferStatus, TransferStatusResponse } from '../types/api';

const FINISHED: ReadonlySet<string> = new Set(['completed', 'failed', 'cancelled', 'interrupted']);

/**
 * What the server is working on, or finished while nobody looked: a batch, a
 * job of its own, or nothing the user has not seen yet.
 */
function whatToShow(server: TransferStatusResponse, queue: TransferQueue | null) {
  const jobId = server.job_id ?? '';
  const isQueued = queue?.batch_id != null && queue.chats.some((chat) => chat.job_id === jobId);
  if (queue?.batch_id && (queue.is_running || isQueued)) {
    const seen = !queue.is_running && isJobDismissed(queue.batch_id);
    return seen ? null : { batchId: queue.batch_id };
  }
  const hasJob = jobId !== '' && server.status !== 'idle';
  const seen = FINISHED.has(server.status) && isJobDismissed(jobId);
  return hasJob && !seen ? { jobId } : null;
}

export default function DashboardPage() {
  const status = useTransferStore((s) => s.status);
  const batchId = useTransferStore((s) => s.batchId);
  const showJob = useTransferStore((s) => s.showJob);
  const showBatch = useTransferStore((s) => s.showBatch);
  const setStatus = useTransferStore((s) => s.setStatus);
  const updateProgress = useTransferStore((s) => s.updateProgress);
  // A transfer started in this page view is already in the store; otherwise ask
  // the server, because the transfer outlives the page (reload, new tab, restart
  // of the browser) and the store does not. Asked again after a result is
  // dismissed: chats may have been left for later.
  const [checked, setChecked] = useState(status !== 'idle' || batchId !== null);
  const [interrupted, setInterrupted] = useState<InterruptedJob | null>(null);
  const checkAgain = useCallback(() => setChecked(false), []);

  useEffect(() => {
    if (checked) return;
    let ignore = false;
    Promise.all([getTransferStatus(), getQueue()])
      .then(([server, queue]) => {
        if (ignore) return;
        const found = whatToShow(server, queue);
        if (found?.batchId) {
          showBatch(found.batchId);
        } else if (found?.jobId) {
          showJob(found.jobId);
          if (server.progress) updateProgress(server.progress as unknown as BackendProgress);
          setStatus(server.status as TransferStatus);
        }
        setInterrupted(server.interrupted ?? null);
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
  }, [checked, showJob, showBatch, setStatus, updateProgress]);

  if (!checked) {
    return <LoadingSpinner />;
  }

  if (batchId !== null) {
    return (
      <div className="max-w-3xl mx-auto">
        <QueueProgress batchId={batchId} onDismiss={checkAgain} />
      </div>
    );
  }
  if (status !== 'idle') {
    return (
      <div className="max-w-3xl mx-auto">
        <TransferProgress onDismiss={checkAgain} />
      </div>
    );
  }
  return (
    <div className="max-w-6xl mx-auto">
      {interrupted && (
        <InterruptedJobBanner
          job={interrupted}
          onContinued={(started) => {
            setInterrupted(null);
            if (started.batch_id !== undefined) showBatch(started.batch_id);
            else showJob(started.job_id);
          }}
          onDiscarded={() => setInterrupted(null)}
        />
      )}
      <TransferBuilder />
    </div>
  );
}
