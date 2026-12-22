import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import LandingPage from '../../src/pages/LandingPage';

const passTime = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function renderPage() {
  render(
    <MemoryRouter>
      <LandingPage />
    </MemoryRouter>,
  );
}

/** The chats that have arrived in the demonstration's new account. */
function arrived(): string[] {
  const lists = within(screen.getByRole('group', { name: 'Demonstration' })).getAllByRole('list');
  return within(lists[1]!).queryAllByRole('listitem').map((row) => row.textContent ?? '');
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('LandingPage', () => {
  it('moves the picked chats one after another', async () => {
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: /Climbing club/ }));

    await passTime(1000);
    expect(arrived()[0]).toMatch(/\d+ of 1,284/);
    expect(arrived()[1]).toContain('0 of 947');

    await passTime(4000);
    expect(arrived()[0]).toContain('1,284 messages');
    expect(arrived()[1]).toContain('947 messages');
    expect(vi.getTimerCount()).toBe(0);
  });

  it('can be tried again once every chat has arrived', async () => {
    renderPage();
    for (const button of screen.getAllByRole('button', { name: /messages/ })) fireEvent.click(button);
    await passTime(10_000);

    fireEvent.click(screen.getByRole('button', { name: 'Start over' }));

    expect(screen.getByText('Chats arrive here')).toBeInTheDocument();
  });

  it('says how long a transfer takes', () => {
    renderPage();
    const slider = screen.getByRole('slider', { name: 'How many messages do you have?' });
    expect(screen.getByText('take about 1 h 15 min')).toBeInTheDocument();

    fireEvent.change(slider, { target: { value: '7' } });

    expect(screen.getByText('50,000 messages')).toBeInTheDocument();
    expect(screen.getByText('take about 33 days')).toBeInTheDocument();
  });

  it('links to the real repository', () => {
    renderPage();

    for (const link of screen.getAllByRole('link', { name: 'Source code' })) {
      expect(link).toHaveAttribute('href', 'https://github.com/bolin8017/telegram-message-migrator');
    }
  });
});
