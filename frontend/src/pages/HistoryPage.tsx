import { useEffect, useRef } from 'react';
import { useInfiniteQuery, useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router';
import { getHistory, repeatTransfer } from '../api/transfer';
import { chatTitle } from '../features/dashboard/chatTitle';
import HistoryJobRow from '../features/history/HistoryJobRow';
import { groupJobs } from '../features/history/groupJobs';
import { useChats } from '../hooks/useChats';
import { useTransferStore } from '../stores/transferStore';
import type { AccountKey, HistoryJob } from '../types/api';

/** The account a job writes to. */
function destinationAccount(job: HistoryJob): AccountKey {
  return job.source_account === 'account_a' ? 'account_b' : 'account_a';
}

/** Names of chats by id, in the account they belong to. The server keeps ids only. */
function useChatNames(jobs: HistoryJob[]) {
  const { t } = useTranslation();
  const chats = { account_a: useChats('account_a'), account_b: useChats('account_b') };

  // A chat that a job created after its account's list was read is not in that
  // list. Read it again, once: the chat may also have been deleted since.
  const readAgain = useRef(new Set<AccountKey>());
  useEffect(() => {
    for (const job of jobs) {
      const account = destinationAccount(job);
      const { data, dataUpdatedAt, refetch } = chats[account];
      const isNew = Date.parse(job.updated_at) > dataUpdatedAt && job.dest_chat_id !== null;
      if (data && isNew && !readAgain.current.has(account) && !data.some((chat) => chat.id === job.dest_chat_id)) {
        readAgain.current.add(account);
        void refetch();
      }
    }
  });

  return (account: AccountKey, id: number) => {
    const list = chats[account].data;
    if (!list) return '…';
    const chat = list.find((candidate) => candidate.id === id);
    return chat ? chatTitle(chat, t) : t('history.unknownChat', { id });
  };
}

export default function HistoryPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const showJob = useTransferStore((s) => s.showJob);
  const showBatch = useTransferStore((s) => s.showBatch);
  const reset = useTransferStore((s) => s.reset);

  const { data, isLoading, error, fetchNextPage, hasNextPage, isFetchingNextPage } = useInfiniteQuery({
    queryKey: ['transferHistory'],
    queryFn: ({ pageParam }) => getHistory(pageParam),
    initialPageParam: 1,
    getNextPageParam: (last) => (last.has_more ? last.page + 1 : undefined),
    staleTime: 0,
  });
  const jobs = data?.pages.flatMap((page) => page.jobs) ?? [];
  const nameOf = useChatNames(jobs);
  const groups = groupJobs(jobs);

  const repeat = useMutation({
    mutationFn: (first: HistoryJob) => repeatTransfer(first.id, first.batch_id !== null),
    onSuccess: (started) => {
      reset();
      if (started.batch_id !== undefined) showBatch(started.batch_id);
      else showJob(started.job_id);
      navigate('/dashboard');
    },
  });

  function destination(job: HistoryJob): string {
    if (job.target_type === 'saved_messages') return t('chats.savedMessages');
    if (job.dest_chat_id === null) return t('history.noDestination');
    return nameOf(destinationAccount(job), job.dest_chat_id);
  }

  return (
    <div className="max-w-3xl mx-auto space-y-4">
      <div>
        <h1 className="text-2xl font-bold">{t('history.title')}</h1>
        <p className="text-sm text-base-content/60">{t('history.intro')}</p>
      </div>

      {error && <div className="alert alert-error text-sm">{error.message}</div>}
      {repeat.error && <div className="alert alert-error text-sm">{repeat.error.message}</div>}
      {isLoading && <span className="loading loading-spinner" />}

      {data && groups.length === 0 && (
        <div className="card bg-base-100 border border-base-300">
          <div className="card-body items-center text-center">
            <p>{t('history.empty')}</p>
            <Link to="/dashboard" className="btn btn-primary btn-sm">
              {t('history.toBuilder')}
            </Link>
          </div>
        </div>
      )}

      {groups.map((jobs) => {
        const first = jobs[0]!;
        return (
          <section key={first.id} className="card bg-base-100 border border-base-300">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-base-300">
              <div>
                <h2 className="font-semibold">
                  {new Date(first.created_at).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })}
                </h2>
                <p className="text-xs text-base-content/60">
                  {t('confirm.chats', { count: jobs.length })} ·{' '}
                  {t(first.mode === 'copy' ? 'builder.copy' : 'builder.forward')}
                </p>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                title={t('history.repeatWhy')}
                disabled={repeat.isPending}
                onClick={() => repeat.mutate(first)}
              >
                {t('history.repeat')}
              </button>
            </div>
            <ul className="divide-y divide-base-200">
              {jobs.map((job) => (
                <HistoryJobRow key={job.id} job={job} from={nameOf(job.source_account, job.source_chat_id)} to={destination(job)} />
              ))}
            </ul>
          </section>
        );
      })}

      {hasNextPage && (
        <button
          type="button"
          className="btn btn-block btn-ghost"
          disabled={isFetchingNextPage}
          onClick={() => void fetchNextPage()}
        >
          {t('history.more')}
        </button>
      )}
    </div>
  );
}
