import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ChatList from '../../src/features/dashboard/ChatList';
import * as chatsApi from '../../src/api/chats';
import type { ChatInfo } from '../../src/types/api';

vi.mock('../../src/api/chats');
// jsdom has no layout, so the virtual list would render no rows.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 64,
    getVirtualItems: () => Array.from({ length: count }, (_, index) => ({ index, start: index * 64 })),
    measureElement: () => {},
  }),
}));

function chat(id: number, title: string, unread = 0): ChatInfo {
  return { id, title, type: 'group', unread_count: unread, last_message_date: null, is_self: false, can_post: true };
}

function renderList() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ChatList account="account_a" onSelectChat={vi.fn()} selectedChatId={null} />
    </QueryClientProvider>,
  );
}

const titles = () => screen.getAllByText(/^(Zebra|Alpha|Chat \d+)$/).map((el) => el.textContent);

beforeEach(() => {
  vi.resetAllMocks();
});

describe('ChatList', () => {
  it('finds a chat far down the list', async () => {
    const many = Array.from({ length: 300 }, (_, i) => chat(i, `Chat ${i}`));
    vi.mocked(chatsApi.listChats).mockResolvedValue({ chats: [...many, chat(999, 'Zebra')] });
    renderList();
    await screen.findByText('Chat 0');

    await userEvent.type(screen.getByPlaceholderText('Search chats...'), 'zeb');

    expect(titles()).toEqual(['Zebra']);
  });

  it('sorts all chats, not only the first ones', async () => {
    const many = Array.from({ length: 80 }, (_, i) => chat(i, `Chat ${i}`));
    vi.mocked(chatsApi.listChats).mockResolvedValue({ chats: [...many, chat(999, 'Alpha', 7)] });
    renderList();
    await screen.findByText('Chat 0');

    await userEvent.selectOptions(screen.getByRole('combobox'), 'Unread');

    expect(titles()[0]).toBe('Alpha');
  });

  it('says why the chats could not be loaded', async () => {
    vi.mocked(chatsApi.listChats).mockRejectedValue(new Error('Cannot connect to Telegram. Please try again.'));
    renderList();

    expect(await screen.findByText(/Cannot connect to Telegram/)).toBeInTheDocument();
  });
});
