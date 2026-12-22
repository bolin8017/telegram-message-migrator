import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import HistoryPage from '../../src/pages/HistoryPage';
import * as chatsApi from '../../src/api/chats';
import * as transferApi from '../../src/api/transfer';
import { ApiError } from '../../src/api/client';
import { useTransferStore } from '../../src/stores/transferStore';
import type { HistoryJob } from '../../src/types/api';
import { chat } from '../chats';

vi.mock('../../src/api/chats');
vi.mock('../../src/api/transfer', async (original) => ({
  ...(await original<typeof transferApi>()),
  getHistory: vi.fn(),
  getUnsentMessages: vi.fn(),
  repeatTransfer: vi.fn(),
}));

const CLUB = -1001234567890;

function job(id: string, fields: Partial<HistoryJob> = {}): HistoryJob {
  return {
    id,
    source_chat_id: CLUB,
    dest_chat_id: -1009000,
    mode: 'forward',
    target_type: 'new_chat',
    batch_id: null,
    source_account: 'account_a',
    status: 'completed',
    total_messages: 10,
    transferred_count: 9,
    failed_count: 1,
    skipped_count: 0,
    created_at: '2026-12-20T10:00:00+00:00',
    updated_at: '2026-12-20T11:00:00+00:00',
    ...fields,
  };
}

function renderHistory(jobs: HistoryJob[]) {
  vi.mocked(transferApi.getHistory).mockResolvedValue({ jobs, page: 1, total: jobs.length, has_more: false });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/history']}>
        <Routes>
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/dashboard" element={<p>the dashboard</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  useTransferStore.getState().reset();
  vi.mocked(chatsApi.listChats).mockImplementation(async (account) => ({
    chats: account === 'account_a' ? [chat(CLUB, 'Club'), chat(7, 'Family')] : [chat(-1009000, 'Club (new)')],
  }));
});

describe('HistoryPage', () => {
  it('names the chats in the account each belongs to, and keeps a batch together', async () => {
    renderHistory([
      job('1', { batch_id: 'b' }),
      job('2', { batch_id: 'b', source_chat_id: 7, target_type: 'saved_messages', dest_chat_id: 222 }),
      job('3', { source_chat_id: 404, dest_chat_id: null, status: 'failed' }),
    ]);

    expect(await screen.findAllByRole('heading', { level: 2 })).toHaveLength(2);
    const rows = await screen.findAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('Club → Club (new)');
    expect(rows[1]).toHaveTextContent('Family → Saved Messages');
    expect(rows[2]).toHaveTextContent('Chat 404 (no longer in the account) → nothing was sent');
  });

  it('lists what could not be sent, with a link to the message where there is one', async () => {
    vi.mocked(transferApi.getUnsentMessages).mockResolvedValue({
      messages: [{ message_id: 42, status: 'skipped', reason: 'Poll cannot be copied' }],
      has_more: false,
    });
    renderHistory([job('1')]);

    await userEvent.click(await screen.findByRole('button', { name: 'What was not transferred?' }));

    expect(await screen.findByRole('link', { name: '#42' })).toHaveAttribute('href', 'https://t.me/c/1234567890/42');
    expect(screen.getByText(/Poll cannot be copied/)).toBeInTheDocument();
  });

  it('runs a whole batch again and shows it', async () => {
    vi.mocked(transferApi.repeatTransfer).mockResolvedValue({ batch_id: 'new-batch' });
    renderHistory([job('1', { batch_id: 'b' }), job('2', { batch_id: 'b', source_chat_id: 7 })]);

    await userEvent.click(await screen.findByRole('button', { name: 'Transfer what is new' }));

    expect(await screen.findByText('the dashboard')).toBeInTheDocument();
    expect(transferApi.repeatTransfer).toHaveBeenCalledWith('1', true);
    expect(useTransferStore.getState().batchId).toBe('new-batch');
  });

  it('says why a transfer cannot run again', async () => {
    vi.mocked(transferApi.repeatTransfer).mockRejectedValue(new ApiError(409, 'A transfer is already in progress'));
    renderHistory([job('1')]);

    await userEvent.click(await screen.findByRole('button', { name: 'Transfer what is new' }));

    expect(await screen.findByText('A transfer is already in progress')).toBeInTheDocument();
  });

  it('points to the first transfer when there is none', async () => {
    renderHistory([]);

    const card = (await screen.findByText('Nothing has been transferred yet.')).parentElement!;
    expect(within(card).getByRole('link', { name: 'Start a transfer' })).toHaveAttribute('href', '/dashboard');
  });

  it('reads the chat list again, once, for a chat created after it was read', async () => {
    const later = new Date(Date.now() + 60_000).toISOString();
    const lists = [[chat(5, 'Old')], [chat(5, 'Old'), chat(-1009000, 'Club (new)')]];
    vi.mocked(chatsApi.listChats).mockImplementation(async (account) => ({
      chats: account === 'account_a' ? [chat(CLUB, 'Club')] : (lists.shift() ?? []),
    }));

    renderHistory([job('1', { updated_at: later }), job('2', { updated_at: later, dest_chat_id: -404 })]);

    expect(await screen.findByText(/Club \(new\)/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/-404/)).toBeInTheDocument());
    expect(vi.mocked(chatsApi.listChats).mock.calls.filter(([account]) => account === 'account_b')).toHaveLength(2);
  });
});
