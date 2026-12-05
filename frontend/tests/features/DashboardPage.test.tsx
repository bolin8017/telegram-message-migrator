import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import DashboardPage from '../../src/pages/DashboardPage';
import { useTransferStore } from '../../src/stores/transferStore';
import * as transferApi from '../../src/api/transfer';

vi.mock('../../src/api/transfer');

const getTransferStatus = vi.mocked(transferApi.getTransferStatus);

class SilentEventSource {
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {}
  addEventListener() {}
  close() {}
}

function renderDashboard() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <DashboardPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const PROGRESS = {
  total_messages: 1200,
  transferred_count: 900,
  failed_count: 1,
  skipped_count: 2,
  current_message_id: 5,
  percent: 75,
  elapsed_seconds: 3600,
  estimated_remaining_seconds: 1200,
  last_error: null,
  is_rate_limited: false,
  rate_limit_wait_seconds: null,
};

/** In-memory Web Storage: the suite must not depend on which runtime provides localStorage. */
function memoryStorage(): Storage {
  const items = new Map<string, string>();
  return {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => void items.set(key, String(value)),
    removeItem: (key) => void items.delete(key),
    clear: () => items.clear(),
    key: (index) => [...items.keys()][index] ?? null,
    get length() {
      return items.size;
    },
  };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal('EventSource', SilentEventSource);
  vi.stubGlobal('localStorage', memoryStorage());
  useTransferStore.getState().reset();
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
  vi.mocked(transferApi.estimateCount).mockResolvedValue({ count: 0, total: 0, capped: false });
  vi.mocked(transferApi.getTargetChats).mockResolvedValue({ chats: [] });
});

afterEach(() => {
  // Unmount first: an effect still queued when the test body returns (the SSE
  // connection opens in one) must run while the globals it uses are stubbed.
  cleanup();
  vi.unstubAllGlobals();
});

describe('DashboardPage', () => {
  it('shows the running job again after a page reload', async () => {
    getTransferStatus.mockResolvedValue({ job_id: 'abc123', status: 'running', progress: PROGRESS });

    renderDashboard();

    expect(await screen.findByText('Transfer Progress')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel Transfer' })).toBeInTheDocument();
    expect(screen.getByText(/1,200 transferred/)).toBeInTheDocument();
    expect(useTransferStore.getState().jobId).toBe('abc123');
  });

  it('shows the builder when the server has no job', async () => {
    getTransferStatus.mockResolvedValue({ job_id: '', status: 'pending', progress: null });

    renderDashboard();

    expect(await screen.findByRole('button', { name: 'Start Transfer' })).toBeInTheDocument();
    expect(screen.queryByText('Transfer Progress')).not.toBeInTheDocument();
  });

  it('shows the result of a job that finished while the page was closed', async () => {
    getTransferStatus.mockResolvedValue({
      job_id: 'abc123',
      status: 'completed',
      progress: { ...PROGRESS, transferred_count: 1197, percent: 100 },
    });

    renderDashboard();

    expect(await screen.findByText('Transfer completed!')).toBeInTheDocument();
  });

  it('does not bring back a finished job the user already dismissed', async () => {
    getTransferStatus.mockResolvedValue({ job_id: 'abc123', status: 'completed', progress: PROGRESS });
    const first = renderDashboard();
    await userEvent.setup().click(await screen.findByRole('button', { name: 'New Transfer' }));
    first.unmount();
    useTransferStore.getState().reset();

    renderDashboard();

    expect(await screen.findByRole('button', { name: 'Start Transfer' })).toBeInTheDocument();
    expect(screen.queryByText('Transfer completed!')).not.toBeInTheDocument();
  });

  it('falls back to the builder when the status cannot be read', async () => {
    getTransferStatus.mockRejectedValue(new Error('network'));

    renderDashboard();

    expect(await screen.findByRole('button', { name: 'Start Transfer' })).toBeInTheDocument();
  });

  it('says so when a finished job left messages untransferred', async () => {
    getTransferStatus.mockResolvedValue({
      job_id: 'abc123',
      status: 'completed',
      progress: { ...PROGRESS, transferred_count: 50000, remaining_count: 30000, remaining_from: '2026-03-14' },
    });

    renderDashboard();

    const warning = await screen.findByRole('alert');
    expect(warning).toHaveTextContent('30,000 newer messages are left');
    expect(warning).toHaveTextContent('date range starting 2026-03-14');
  });

  it('shows no shortfall warning for a job that transferred everything', async () => {
    getTransferStatus.mockResolvedValue({ job_id: 'abc123', status: 'completed', progress: PROGRESS });

    renderDashboard();

    await screen.findByText('Transfer completed!');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('DashboardPage after a server restart', () => {
  const INTERRUPTED = {
    job_id: 'old-job',
    source_chat_id: 1001,
    mode: 'forward',
    transferred_count: 900,
    total_messages: 1200,
    interrupted_at: '2026-12-05T04:00:00+00:00',
  };

  it('offers the interrupted job above the builder, and shows its progress once continued', async () => {
    getTransferStatus.mockResolvedValue({ job_id: '', status: 'pending', progress: null, interrupted: INTERRUPTED });
    vi.mocked(transferApi.continueInterruptedJob).mockResolvedValue({ job_id: 'new-job' });
    renderDashboard();

    expect(await screen.findByText('A transfer was interrupted by a server restart')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start Transfer' })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Continue' }));

    expect(await screen.findByText('Transfer Progress')).toBeInTheDocument();
    expect(useTransferStore.getState().jobId).toBe('new-job');
  });

  it('shows no banner when nothing was interrupted', async () => {
    getTransferStatus.mockResolvedValue({ job_id: '', status: 'pending', progress: null, interrupted: null });
    renderDashboard();

    expect(await screen.findByRole('button', { name: 'Start Transfer' })).toBeInTheDocument();
    expect(screen.queryByText(/interrupted by a server restart/)).not.toBeInTheDocument();
  });
});
