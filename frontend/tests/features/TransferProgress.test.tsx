import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import TransferProgress from '../../src/features/dashboard/TransferProgress';
import { useTransferStore } from '../../src/stores/transferStore';
import * as transferApi from '../../src/api/transfer';

vi.mock('../../src/api/transfer');

class FakeEventSource {
  static last: FakeEventSource | null = null;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners: Record<string, ((e: unknown) => void)[]> = {};
  constructor(public url: string) {
    FakeEventSource.last = this;
  }
  addEventListener(name: string, handler: (e: unknown) => void) {
    (this.listeners[name] ??= []).push(handler);
  }
  close() {}
  emit(name: string, data: unknown) {
    for (const handler of this.listeners[name] ?? []) handler({ data: JSON.stringify(data) });
  }
}

const RUNNING = {
  total_messages: 200,
  transferred_count: 20,
  failed_count: 0,
  skipped_count: 0,
  percent: 10,
  elapsed_seconds: 60,
  estimated_remaining_seconds: 540,
  last_error: null,
  is_rate_limited: false,
  rate_limit_wait_seconds: null,
  mode: 'forward',
};

function renderProgress(progress: Record<string, unknown> = RUNNING) {
  useTransferStore.setState({ jobId: 'abc123', status: 'running' });
  useTransferStore.getState().updateProgress(progress);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TransferProgress />
    </QueryClientProvider>,
  );
  return FakeEventSource.last!;
}

function emit(source: FakeEventSource, name: string, data: unknown) {
  act(() => source.emit(name, data));
}

beforeEach(() => {
  vi.resetAllMocks();
  FakeEventSource.last = null;
  vi.stubGlobal('EventSource', FakeEventSource);
  useTransferStore.getState().reset();
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
  vi.mocked(transferApi.getTransferStatus).mockResolvedValue({ job_id: 'abc123', status: 'running', progress: null });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('TransferProgress', () => {
  it('subscribes to exactly the events the server forwards', () => {
    // The route drops every event type that is not in its _TRANSFER_EVENTS set.
    const route = readFileSync(resolve(__dirname, '../../../app/routes/transfer.py'), 'utf8');
    const block = /_TRANSFER_EVENTS = frozenset\(\s*\{([^}]*)\}/.exec(route)?.[1] ?? '';
    const forwarded = [...block.matchAll(/"([a-z_]+)"/g)].map((match) => match[1]);

    const source = renderProgress();

    // Both directions: an event the route drops never arrives, and an event the
    // view ignores is something the user is not told.
    expect(forwarded).toContain('progress');
    expect([...forwarded].sort()).toEqual(Object.keys(source.listeners).sort());
  });

  it('says the chat is being read while there is no plan yet', () => {
    renderProgress({ ...RUNNING, total_messages: 0, transferred_count: 0, percent: 0 });

    expect(screen.getByText(/Reading the source chat/)).toBeInTheDocument();
    expect(screen.queryByText(/0 \/ 0 transferred/)).not.toBeInTheDocument();
  });

  it('shows how messages are being transferred, including a fallback to copy', () => {
    const source = renderProgress({ ...RUNNING, mode: 'relay_forward' });
    expect(screen.getByText(/Forwarding through a relay group/)).toBeInTheDocument();

    emit(source, 'progress', { ...RUNNING, mode: 'copy' });

    expect(screen.getByText(/Copying as new messages/)).toBeInTheDocument();
  });

  it('shows the file that is being downloaded or uploaded and clears it afterwards', () => {
    const source = renderProgress({ ...RUNNING, mode: 'copy' });

    emit(source, 'file_progress', { message_id: 7, phase: 'upload', percent: 40, size_mb: 12.3 });
    expect(screen.getByText(/Uploading file: 40% of 12.3 MB/)).toBeInTheDocument();

    emit(source, 'message_transferred', { message_id: 7 });
    expect(screen.queryByText(/Uploading file/)).not.toBeInTheDocument();
  });

  it('lists skipped and failed messages with their reasons', () => {
    const source = renderProgress();

    emit(source, 'message_skipped', { message_id: 12, reason: 'Game cannot be copied' });
    emit(source, 'message_failed', { message_id: 15, error: 'Connection lost' });

    expect(screen.getByText('2 messages were not transferred')).toBeInTheDocument();
    expect(screen.getByText(/#12/)).toHaveTextContent('skipped: Game cannot be copied');
    expect(screen.getByText(/#15/)).toHaveTextContent('failed: Connection lost');
  });

  it('keeps that list on the result screen', () => {
    const source = renderProgress();
    emit(source, 'message_skipped', { message_id: 12, reason: 'Game cannot be copied' });

    emit(source, 'job_completed', { total: 200, transferred: 199, failed: 0, skipped: 1, remaining: 0 });

    expect(screen.getByText('Transfer completed!')).toBeInTheDocument();
    expect(screen.getByText('1 message was not transferred')).toBeInTheDocument();
  });

  it('remembers only the most recent hundred reasons', () => {
    const source = renderProgress();

    act(() => {
      for (let id = 1; id <= 130; id++) source.emit('message_skipped', { message_id: id, reason: 'Poll could not be copied' });
    });

    expect(useTransferStore.getState().issues).toHaveLength(100);
    expect(useTransferStore.getState().issues[0]!.messageId).toBe(31);
    expect(screen.getByText('130 messages were not transferred')).toBeInTheDocument();
  });
});

describe('TransferProgress at the daily cap', () => {
  const RESUME_AT = '2027-01-16T12:00:00+00:00';

  it('says when the job continues instead of showing it as paused', () => {
    const source = renderProgress();

    emit(source, 'daily_cap', { remaining: 0, resume_at: RESUME_AT });

    expect(screen.getByRole('status')).toHaveTextContent(/Daily message cap reached\. The job continues by itself on .*16/);
    expect(useTransferStore.getState().status).toBe('running');
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument();
  });

  it('keeps the notice when the connection drops', () => {
    const source = renderProgress();
    emit(source, 'daily_cap', { remaining: 0, resume_at: RESUME_AT });

    act(() => source.onerror?.());

    expect(screen.getByRole('status')).toHaveTextContent(/continues by itself/);
  });

  it('shows the notice again after a reload, from the job status', async () => {
    vi.mocked(transferApi.getTransferStatus).mockResolvedValue({
      job_id: 'abc123',
      status: 'running',
      progress: { ...RUNNING, daily_cap_resume_at: RESUME_AT },
    });

    const source = renderProgress();
    act(() => source.onopen?.()); // the stream connects and the view reads the job's state

    expect(await screen.findByRole('status')).toHaveTextContent(/continues by itself/);
  });

  it('removes the notice when messages flow again', () => {
    const source = renderProgress();
    emit(source, 'daily_cap', { remaining: 0, resume_at: RESUME_AT });

    emit(source, 'progress', { ...RUNNING, transferred_count: 21, daily_cap_resume_at: null });

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});

describe('TransferProgress when an earlier job already transferred messages', () => {
  it('says so while the rest is being sent', () => {
    renderProgress({ ...RUNNING, skipped_count: 150, already_transferred_count: 150 });

    expect(screen.getByText(/150 messages were already transferred by an earlier job and are not sent again/)).toBeInTheDocument();
  });

  it('does not report a job with nothing left to send as a plain success with zero messages', () => {
    const source = renderProgress({ ...RUNNING, transferred_count: 0, skipped_count: 200, already_transferred_count: 200 });

    emit(source, 'job_completed', { total: 200, transferred: 0, failed: 0, skipped: 200, remaining: 0, already_transferred: 200 });

    expect(screen.getByText('Nothing left to send')).toBeInTheDocument();
    expect(screen.getByText(/All 200 messages in this range were already transferred by an earlier job/)).toBeInTheDocument();
    expect(screen.queryByText('Transfer completed!')).not.toBeInTheDocument();
  });
});

describe('TransferProgress during a FloodWait', () => {
  it('shows the wait Telegram imposed, and removes it when messages flow again', () => {
    const source = renderProgress();

    emit(source, 'rate_limited', { wait_seconds: 95 });
    expect(screen.getByText(/Rate limited by Telegram\. Please wait 1:35/)).toBeInTheDocument();

    emit(source, 'progress', { ...RUNNING, transferred_count: 21 });
    expect(screen.queryByText(/Rate limited by Telegram/)).not.toBeInTheDocument();
  });
});

describe('TransferProgress when the job is paused from elsewhere', () => {
  it('follows a pause and a resume it did not make itself', () => {
    const source = renderProgress();

    emit(source, 'job_paused', {});
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument();

    emit(source, 'job_resumed', {});
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument();
  });
});

describe('TransferProgress while the server has no connection to Telegram', () => {
  it('says that the job waits, until messages flow again', () => {
    const source = renderProgress();

    emit(source, 'progress', { ...RUNNING, is_reconnecting: true });
    expect(screen.getByText(/lost its connection to Telegram/)).toBeInTheDocument();

    emit(source, 'progress', { ...RUNNING, is_reconnecting: false });
    expect(screen.queryByText(/lost its connection to Telegram/)).not.toBeInTheDocument();
  });
});
