import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import QueueProgress from '../../src/features/dashboard/QueueProgress';
import * as transferApi from '../../src/api/transfer';
import { useTransferStore } from '../../src/stores/transferStore';
import type { QueuedChat, TransferQueue } from '../../src/types/api';

vi.mock('../../src/api/transfer');

const streams: string[] = [];
class SilentEventSource {
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    streams.push(url);
  }
  addEventListener() {}
  close() {}
}

function queued(id: number, title: string, fields: Partial<QueuedChat> = {}): QueuedChat {
  return {
    job_id: `job-${id}`,
    chat_id: id,
    title,
    status: 'queued',
    total_messages: 0,
    transferred_count: 0,
    failed_count: 0,
    skipped_count: 0,
    already_transferred_count: 0,
    remaining_count: 0,
    error: null,
    ...fields,
  };
}

const RUNNING: TransferQueue = {
  batch_id: 'batch-1',
  is_running: true,
  current_job_id: 'job-2',
  stopped_reason: null,
  chats: [
    queued(1, 'Family', { status: 'completed', total_messages: 40, transferred_count: 38, failed_count: 2 }),
    queued(2, 'Club', { status: 'running', total_messages: 100, transferred_count: 25 }),
    queued(3, 'Archive'),
  ],
};

function renderQueue(queue: TransferQueue, onDismiss = vi.fn()) {
  vi.mocked(transferApi.getQueue).mockResolvedValue(queue);
  useTransferStore.getState().showBatch('batch-1');
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <QueueProgress batchId="batch-1" onDismiss={onDismiss} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onDismiss;
}

const row = (title: string) => within(screen.getAllByRole('listitem').find((li) => li.textContent?.includes(title))!);

beforeEach(() => {
  vi.resetAllMocks();
  streams.length = 0;
  vi.stubGlobal('EventSource', SilentEventSource);
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});

afterEach(() => {
  cleanup(); // before the globals its effects use are gone
  vi.unstubAllGlobals();
  useTransferStore.getState().reset();
});

describe('QueueProgress', () => {
  it('shows how each chat is doing and follows the one in hand', async () => {
    renderQueue(RUNNING);

    expect(await screen.findByText(/1 of 3 chats done/)).toHaveTextContent('63 messages transferred');
    expect(row('Family').getByText('38 sent · 2 failed')).toBeInTheDocument();
    expect(row('Club').getByText('25 of 100')).toBeInTheDocument();
    expect(row('Archive').getByText('Waiting')).toBeInTheDocument();
    await waitFor(() => expect(streams).toEqual(['/api/transfer/progress/job-2']));
    expect(screen.getByRole('button', { name: 'Skip this chat' })).toBeInTheDocument();
  });

  it('takes a waiting chat out', async () => {
    vi.mocked(transferApi.removeFromQueue).mockResolvedValue({ status: 'removed' });
    renderQueue(RUNNING);

    await userEvent.click(await screen.findByRole('button', { name: 'Leave out Archive' }));

    expect(vi.mocked(transferApi.removeFromQueue).mock.calls[0]![0]).toBe('job-3');
    expect(screen.queryByRole('button', { name: 'Leave out Family' })).not.toBeInTheDocument();
  });

  it('asks before it stops everything', async () => {
    vi.mocked(transferApi.cancelQueue).mockResolvedValue({ status: 'cancelled' });
    renderQueue(RUNNING);

    await userEvent.click(await screen.findByRole('button', { name: 'Stop everything' }));
    expect(transferApi.cancelQueue).not.toHaveBeenCalled();
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Stop everything' }));

    expect(transferApi.cancelQueue).toHaveBeenCalledOnce();
  });

  it('says why it stopped early, and leaves on request', async () => {
    const onDismiss = renderQueue({
      ...RUNNING,
      is_running: false,
      current_job_id: null,
      stopped_reason: 'Telegram has limited this account from sending messages',
      chats: [
        queued(1, 'Family', { status: 'failed', error: 'Telegram has limited this account from sending messages' }),
        queued(2, 'Club', { status: 'interrupted' }),
      ],
    });

    expect(await screen.findByRole('alert')).toHaveTextContent(/an account cannot go on: Telegram has limited/);
    expect(row('Club').getByText('Left for later')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'New Transfer' }));

    expect(onDismiss).toHaveBeenCalled();
    expect(useTransferStore.getState().batchId).toBeNull();
  });
});
