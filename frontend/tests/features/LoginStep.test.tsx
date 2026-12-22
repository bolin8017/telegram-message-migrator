import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithQueries } from '../queries';
import LoginStep from '../../src/features/onboarding/LoginStep';
import { ApiError } from '../../src/api/client';
import * as authApi from '../../src/api/auth';

vi.mock('../../src/api/auth');

const sendCode = vi.mocked(authApi.sendCode);
const submitCode = vi.mocked(authApi.submitCode);

beforeEach(() => {
  vi.resetAllMocks();
  sendCode.mockResolvedValue({ status: 'code_sent' });
});

async function requestCode(phone = '+15550001') {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Phone Number'), phone);
  await user.click(screen.getByRole('button', { name: 'Send Code' }));
  await screen.findByLabelText('Verification Code');
  return user;
}

describe('LoginStep', () => {
  it('shows the reason the server gives when it refuses to send a code', async () => {
    sendCode.mockRejectedValue(
      new ApiError(422, 'Telegram rejected the API credentials. Check your api_id and api_hash.'),
    );
    const user = userEvent.setup();
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);

    await user.type(screen.getByLabelText('Phone Number'), '+15550001');
    await user.click(screen.getByRole('button', { name: 'Send Code' }));

    expect(await screen.findByText(/rejected the API credentials/)).toBeInTheDocument();
  });

  it('explains a rate limit that comes without a wait time', async () => {
    sendCode.mockRejectedValue(new ApiError(429, 'Unknown error'));
    const user = userEvent.setup();
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);

    await user.type(screen.getByLabelText('Phone Number'), '+15550001');
    await user.click(screen.getByRole('button', { name: 'Send Code' }));

    expect(await screen.findByText(/Too many attempts/)).toBeInTheDocument();
  });

  it('can send the code again to the same number', async () => {
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);
    const user = await requestCode('+15550001');

    await user.click(screen.getByRole('button', { name: 'Resend code' }));

    expect(await screen.findByText(/new code was sent/i)).toBeInTheDocument();
    expect(sendCode).toHaveBeenCalledTimes(2);
    expect(sendCode).toHaveBeenLastCalledWith('account_a', '+15550001');
  });

  it('can go back to enter a different number', async () => {
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);
    const user = await requestCode('+15550001');

    await user.click(screen.getByRole('button', { name: 'Use a different number' }));

    expect(screen.getByLabelText('Phone Number')).toHaveValue('+15550001');
    expect(screen.queryByLabelText('Verification Code')).not.toBeInTheDocument();
  });

  it('returns to the phone step when the login in progress is gone', async () => {
    submitCode.mockRejectedValue(new ApiError(400, 'Login expired. Please request a new code.'));
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} />);
    const user = await requestCode();

    await user.type(screen.getByLabelText('Verification Code'), '12345');
    await user.click(screen.getByRole('button', { name: 'Verify Code' }));

    expect(await screen.findByText('Login expired. Please request a new code.')).toBeInTheDocument();
    expect(screen.getByLabelText('Phone Number')).toBeInTheDocument();
  });

  it('offers a way back to the API credentials when the wizard provides one', async () => {
    const onChangeCredentials = vi.fn();
    const user = userEvent.setup();
    renderWithQueries(<LoginStep account="account_a" onNext={vi.fn()} onChangeCredentials={onChangeCredentials} />);

    await user.click(screen.getByRole('button', { name: 'Change API credentials' }));

    expect(onChangeCredentials).toHaveBeenCalledOnce();
  });
});
