import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen } from '@testing-library/react';
import { renderWithQueries } from '../queries';
import LoginStep from '../../src/features/onboarding/LoginStep';
import { ApiError } from '../../src/api/client';
import * as authApi from '../../src/api/auth';

vi.mock('../../src/api/auth');

const start = vi.mocked(authApi.startQrLogin);
const check = vi.mocked(authApi.checkQrLogin);
const ADA = { name: 'Ada', phone: '15550001', username: null };

const passTime = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

async function openQrLogin() {
  const onNext = vi.fn();
  renderWithQueries(<LoginStep account="account_a" onNext={onNext} />);
  fireEvent.click(screen.getByRole('tab', { name: 'QR code' }));
  await passTime(0);
  return onNext;
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers();
  start.mockResolvedValue({ status: 'waiting', url: 'tg://login?token=1' });
  check.mockResolvedValue({ status: 'waiting', url: 'tg://login?token=1' });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('Login by QR code', () => {
  it('shows a code and goes on once it was scanned', async () => {
    const onNext = await openQrLogin();
    expect(screen.getByRole('img', { name: 'QR code for logging in to Telegram' })).toBeInTheDocument();

    await passTime(2000);
    expect(onNext).not.toHaveBeenCalled();
    check.mockResolvedValue({ status: 'success', user: ADA });
    await passTime(2000);

    expect(onNext).toHaveBeenCalledOnce();
  });

  it('asks for the password of an account that has one', async () => {
    check.mockResolvedValue({ status: '2fa_required' });
    await openQrLogin();
    await passTime(2000);

    expect(screen.getByLabelText('2FA Password')).toBeInTheDocument();
  });

  it('says why it ended and offers a new code', async () => {
    check.mockRejectedValue(new ApiError(400, 'The QR code was not scanned in time. Please try again.'));
    await openQrLogin();
    await passTime(2000);
    expect(screen.getByText(/not scanned in time/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show a new code' }));
    await passTime(0);

    expect(start).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/not scanned in time/)).not.toBeInTheDocument();
  });

  it('keeps asking while the server cannot be reached: the scan may go through meanwhile', async () => {
    check.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockRejectedValueOnce(new ApiError(502, 'Bad Gateway'));
    const onNext = await openQrLogin();
    await passTime(4000);
    expect(screen.getByRole('status')).toHaveTextContent('The server cannot be reached');
    expect(screen.getByRole('img', { name: 'QR code for logging in to Telegram' })).toBeInTheDocument();

    check.mockResolvedValue({ status: 'success', user: ADA });
    await passTime(2000);

    expect(onNext).toHaveBeenCalledOnce();
  });

  it('forgets the chats of the account that was logged in before', async () => {
    const queries = renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);
    queries.setQueryData(['chats', 'account_a'], ['chats of Ada']);
    queries.setQueryData(['chats', 'account_b'], ['chats of Bob']);
    fireEvent.click(screen.getByRole('tab', { name: 'QR code' }));
    await passTime(0);
    check.mockResolvedValue({ status: 'success', user: ADA });
    await passTime(2000);

    expect(queries.getQueryData(['chats', 'account_a'])).toBeUndefined();
    expect(queries.getQueryData(['chats', 'account_b'])).toEqual(['chats of Bob']);
  });

  it('stops asking after switching to the phone number', async () => {
    await openQrLogin();

    fireEvent.click(screen.getByRole('tab', { name: 'Phone number' }));
    await passTime(10000);

    expect(check).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Phone Number')).toBeInTheDocument();
  });
});
