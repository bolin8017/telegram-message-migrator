import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { exportUrl, getUnsentMessages } from '../../api/transfer';
import { serverText } from '../../i18n/serverText';
import { STATUS_BADGE } from '../dashboard/statusBadge';
import { messageLink } from './groupJobs';
import type { HistoryJob } from '../../types/api';

function UnsentMessages({ job }: { job: HistoryJob }) {
  const { t } = useTranslation();
  const { data, isLoading, error } = useQuery({
    queryKey: ['unsent', job.id],
    queryFn: () => getUnsentMessages(job.id),
  });

  if (isLoading) return <span className="loading loading-spinner loading-sm" />;
  if (error) return <p className="text-error">{error.message}</p>;
  if (!data || data.messages.length === 0) return <p className="text-base-content/60">{t('history.nothingUnsent')}</p>;
  return (
    <>
      <ul className="max-h-60 overflow-y-auto space-y-0.5">
        {data.messages.map(({ message_id: id, reason }) => {
          const link = messageLink(job.source_chat_id, id);
          return (
            <li key={id}>
              {link ? (
                <a href={link} target="_blank" rel="noopener noreferrer" className="link link-primary">
                  #{id}
                </a>
              ) : (
                `#${id}`
              )}{' '}
              {serverText(reason ?? 'no reason given')}
            </li>
          );
        })}
      </ul>
      {data.has_more && <p className="text-base-content/60 mt-1">{t('history.moreUnsent', { count: data.messages.length })}</p>}
    </>
  );
}

interface HistoryJobRowProps {
  job: HistoryJob;
  from: string;
  to: string;
}

/** One chat of an earlier transfer: where it went, how it ended, and what is missing. */
export default function HistoryJobRow({ job, from, to }: HistoryJobRowProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const outcome = [t('queue.sent', { count: job.transferred_count })];
  if (job.failed_count > 0) outcome.push(t('queue.failed', { count: job.failed_count }));
  if (job.skipped_count > 0) outcome.push(t('queue.skipped', { count: job.skipped_count }));
  const hasDetails = job.failed_count + job.skipped_count > 0;

  return (
    <li className="px-4 py-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm break-words">
            <span className="font-medium">{from}</span> <span aria-hidden="true">→</span> {to}
          </p>
          <p className="text-xs text-base-content/60">{outcome.join(' · ')}</p>
        </div>
        <span className={`badge badge-sm shrink-0 ${STATUS_BADGE[job.status]}`}>{t(`queue.status.${job.status}`)}</span>
      </div>
      <div className="mt-1 flex flex-wrap gap-x-4 text-xs">
        {hasDetails && (
          <button type="button" className="link link-hover" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? t('history.hideUnsent') : t('history.showUnsent')}
          </button>
        )}
        <a className="link link-hover" href={exportUrl(job.id)} download>
          {t('history.export')}
        </a>
      </div>
      {open && (
        <div className="mt-2 rounded-box bg-base-200 p-3 text-sm">
          <UnsentMessages job={job} />
        </div>
      )}
    </li>
  );
}
