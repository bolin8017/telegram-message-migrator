import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import TransferBuilder from '../../src/features/dashboard/TransferBuilder';
import * as chatsApi from '../../src/api/chats';
import * as transferApi from '../../src/api/transfer';
import { ApiError } from '../../src/api/client';
import { useTransferStore } from '../../src/stores/transferStore';
import { chat } from '../chats';

vi.mock('../../src/api/chats');
vi.mock('../../src/api/transfer');
vi.mock('@tanstack/react-virtual', () => import('../virtual'));

const PACE = { daily_cap: 1500, session_days: null, max_messages: 50000, seconds_per_message: { forward: 4.5, copy: 4.95 } };
const COUNTS: Record<number, number> = { 1: 100, 2: 200, 3: 60000 };

beforeEach(() => {
  vi.resetAllMocks();
  useTransferStore.getState().reset();
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  vi.mocked(chatsApi.listChats).mockImplementation(async (account) => ({
    chats:
      account === 'account_a'
        ? [chat(1, 'Family'), chat(2, 'Club'), chat(3, 'Archive'), chat(4, 'Me', { type: 'user', is_self: true })]
        : [chat(50, 'Backup')],
  }));
  vi.mocked(transferApi.estimateCount).mockImplementation(async (id) => ({ count: COUNTS[id] ?? 0, pace: PACE }));
});

async function renderBuilder() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TransferBuilder />
    </QueryClientProvider>,
  );
  await screen.findByRole('checkbox', { name: /Family/ });
  return userEvent.setup();
}

const startButton = () => screen.getAllByRole('button', { name: /^(Start Transfer|Transfer \d+ chats)$/ })[0]!;

async function confirm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(startButton());
  const dialog = await screen.findByRole('dialog');
  await user.click(within(dialog).getByRole('button', { name: /^(Start Transfer|Transfer \d+ chats)$/ }));
}

describe('TransferBuilder', () => {
  it('moves one chat into a new, matching one unless told otherwise', async () => {
    vi.mocked(transferApi.createJob).mockResolvedValue({ job_id: 'job-1' });
    const user = await renderBuilder();

    await user.click(screen.getByRole('checkbox', { name: /Family/ }));
    await confirm(user);

    await waitFor(() => expect(useTransferStore.getState().jobId).toBe('job-1'));
    expect(transferApi.createJob).toHaveBeenCalledWith(
      expect.objectContaining({ source_chat_id: 1, source_account: 'account_a', target_type: 'new_chat', mode: 'forward' }),
    );
    expect(useTransferStore.getState().batchId).toBeNull();
  });

  it('keeps a date range that was set before the chats were chosen', async () => {
    vi.mocked(transferApi.createBatch).mockResolvedValue({ batch_id: 'batch-1' });
    const user = await renderBuilder();
    fireEvent.change(screen.getByLabelText('From', { selector: 'input[type=date]' }), {
      target: { value: '2026-01-01' },
    });

    await user.click(screen.getByRole('checkbox', { name: /Family/ }));
    await user.click(screen.getByRole('checkbox', { name: /Club/ }));
    await confirm(user);

    await waitFor(() => expect(transferApi.createBatch).toHaveBeenCalledOnce());
    expect(vi.mocked(transferApi.createBatch).mock.calls[0]![0].date_from).toBe(new Date(2026, 0, 1).toISOString());
  });

  it('can write author and date into copies, and only into copies', async () => {
    vi.mocked(transferApi.createJob).mockResolvedValue({ job_id: 'job-1' });
    const user = await renderBuilder();
    const option = { name: /Write author and date/ };
    expect(screen.queryByRole('checkbox', option)).not.toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: /Family/ }));
    await user.click(screen.getByRole('radio', { name: /^Copy/ }));
    await user.click(screen.getByRole('checkbox', option));
    await user.click(startButton());
    expect(await screen.findByText('Copy, with author and date')).toBeInTheDocument();
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start Transfer' }));

    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    await waitFor(() =>
      expect(transferApi.createJob).toHaveBeenCalledWith(
        expect.objectContaining({ mode: 'copy', show_origin: true, timezone }),
      ),
    );
  });

  it('moves several chats as one batch, in the order they were picked', async () => {
    vi.mocked(transferApi.createBatch).mockResolvedValue({ batch_id: 'batch-1' });
    const user = await renderBuilder();

    await user.click(screen.getByRole('checkbox', { name: /Club/ }));
    await user.click(screen.getByRole('checkbox', { name: /Family/ }));
    await confirm(user);

    await waitFor(() => expect(useTransferStore.getState().batchId).toBe('batch-1'));
    expect(transferApi.createBatch).toHaveBeenCalledWith(expect.objectContaining({ source_chat_ids: [2, 1] }));
    expect(transferApi.createJob).not.toHaveBeenCalled();
  });

  it('adds up the messages of all chats, each up to what one job sends', async () => {
    const user = await renderBuilder();

    await user.click(screen.getByRole('checkbox', { name: /Club/ }));
    await user.click(screen.getByRole('checkbox', { name: /Archive/ }));

    // 200 + 50,000 of the 60,000
    expect(await screen.findAllByText('About 50,200 messages')).not.toHaveLength(0);
    expect(screen.getAllByText(/1 chat has more messages than one transfer sends \(50,000\)/)).not.toHaveLength(0);
  });

  it("sends one's own Saved Messages to the other account's", async () => {
    vi.mocked(transferApi.createJob).mockResolvedValue({ job_id: 'job-1' });
    const user = await renderBuilder();

    await user.click(screen.getByRole('checkbox', { name: /Saved Messages/ }));
    await confirm(user);

    await waitFor(() =>
      expect(transferApi.createJob).toHaveBeenCalledWith(expect.objectContaining({ target_type: 'saved_messages' })),
    );
  });

  it('asks for a destination before an existing chat can be the target', async () => {
    vi.mocked(transferApi.createJob).mockResolvedValue({ job_id: 'job-1' });
    const user = await renderBuilder();
    await user.click(screen.getByRole('checkbox', { name: /Family/ }));

    await user.click(screen.getByRole('radio', { name: /An existing chat/ }));
    expect(startButton()).toBeDisabled();

    const picker = await screen.findByRole('dialog');
    await user.click(await within(picker).findByRole('radio', { name: /Backup/ }));
    await user.click(within(picker).getByRole('button', { name: 'Select' }));
    await confirm(user);

    await waitFor(() =>
      expect(transferApi.createJob).toHaveBeenCalledWith(
        expect.objectContaining({ target_type: 'manual', target_chat_id: 50 }),
      ),
    );
  });

  it('shows why the server refused to start', async () => {
    vi.mocked(transferApi.createJob).mockRejectedValue(new ApiError(409, 'A transfer is already in progress'));
    const user = await renderBuilder();

    await user.click(screen.getByRole('checkbox', { name: /Family/ }));
    await confirm(user);

    expect(await screen.findByText('A transfer is already in progress')).toBeInTheDocument();
  });

  it('forgets the chats when the direction changes: they belong to the other account', async () => {
    const user = await renderBuilder();
    await user.click(screen.getByRole('checkbox', { name: /Family/ }));

    await user.click(screen.getByRole('button', { name: 'Swap the two accounts' }));

    expect(await screen.findByRole('checkbox', { name: /Backup/ })).not.toBeChecked();
    expect(startButton()).toBeDisabled();
  });
});
