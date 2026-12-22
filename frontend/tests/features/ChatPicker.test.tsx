import { describe, it, expect, vi, beforeEach } from 'vitest';
import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ChatPicker from '../../src/features/dashboard/ChatPicker';
import * as chatsApi from '../../src/api/chats';
import type { ChatInfo } from '../../src/types/api';
import { chat } from '../chats';

vi.mock('../../src/api/chats');
vi.mock('@tanstack/react-virtual', () => import('../virtual'));

function Harness(props: { multiple?: boolean; postableOnly?: boolean }) {
  const [selected, setSelected] = useState<ChatInfo[]>([]);
  return (
    <>
      <ChatPicker account="account_a" selected={selected} onChange={setSelected} {...props} />
      <output>{selected.map((c) => c.title).join(', ')}</output>
    </>
  );
}

async function renderPicker(chats: ChatInfo[], props: { multiple?: boolean; postableOnly?: boolean } = {}) {
  vi.mocked(chatsApi.listChats).mockResolvedValue({ chats });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Harness {...props} />
    </QueryClientProvider>,
  );
  await screen.findAllByRole(props.multiple ? 'checkbox' : 'radio');
}

const chosen = () => screen.getAllByRole('status').at(-1)!.textContent;

beforeEach(() => {
  vi.resetAllMocks();
});

describe('ChatPicker', () => {
  it('finds a chat far down the list', async () => {
    const many = Array.from({ length: 300 }, (_, i) => chat(i, `Chat ${i}`));
    await renderPicker([...many, chat(999, 'Zebra')], { multiple: true });

    await userEvent.type(screen.getByRole('searchbox'), 'zeb');

    expect(screen.getAllByRole('checkbox')).toHaveLength(1);
    expect(screen.getByText('Zebra')).toBeInTheDocument();
  });

  it('sorts all chats, not only the first ones', async () => {
    const many = Array.from({ length: 80 }, (_, i) => chat(i, `Chat ${i}`));
    await renderPicker([...many, chat(999, 'Alpha', { unread_count: 7 })], { multiple: true });

    await userEvent.selectOptions(screen.getByRole('combobox'), 'Unread');

    expect(screen.getAllByRole('checkbox')[0]!.closest('label')).toHaveTextContent('Alpha');
  });

  it('selects everything of one kind and keeps what was selected before', async () => {
    await renderPicker(
      [chat(1, 'Ada', { type: 'user' }), chat(2, 'Club'), chat(3, 'News', { type: 'channel' }), chat(4, 'Team')],
      { multiple: true },
    );

    await userEvent.click(screen.getByRole('checkbox', { name: /Ada/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Groups' }));
    await userEvent.click(screen.getByRole('button', { name: 'Select all 2' }));

    expect(chosen()).toBe('Ada, Club, Team');

    await userEvent.click(screen.getByRole('button', { name: 'Deselect these' }));
    expect(chosen()).toBe('Ada');
  });

  it('takes one chat at a time when only one can be the answer', async () => {
    await renderPicker([chat(1, 'Ada'), chat(2, 'Club')]);

    await userEvent.click(screen.getByRole('radio', { name: /Ada/ }));
    await userEvent.click(screen.getByRole('radio', { name: /Club/ }));

    expect(chosen()).toBe('Club');
    expect(screen.queryByRole('button', { name: /Select all/ })).not.toBeInTheDocument();
  });

  it('leaves out channels the account can only read when asked for a destination', async () => {
    await renderPicker([chat(1, 'News', { type: 'channel', can_post: false }), chat(2, 'Club')], { postableOnly: true });

    expect(screen.queryByText('News')).not.toBeInTheDocument();
    expect(screen.getByText('Club')).toBeInTheDocument();
  });

  it('calls the own chat Saved Messages', async () => {
    await renderPicker([chat(1, 'Ada', { type: 'user', is_self: true })]);

    expect(screen.getByText('Saved Messages')).toBeInTheDocument();
  });

  it('says why the chats could not be loaded', async () => {
    vi.mocked(chatsApi.listChats).mockRejectedValue(new Error('Cannot connect to Telegram. Please try again.'));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Harness />
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/Cannot connect to Telegram/)).toBeInTheDocument();
  });
});
