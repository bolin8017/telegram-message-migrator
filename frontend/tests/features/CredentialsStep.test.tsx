import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CredentialsStep from '../../src/features/onboarding/CredentialsStep';
import { ApiError } from '../../src/api/client';
import * as setupApi from '../../src/api/setup';

vi.mock('../../src/api/setup');

const own = vi.mocked(setupApi.setupCredentials);
const site = vi.mocked(setupApi.acceptSiteCredentials);

beforeEach(() => {
  vi.resetAllMocks();
  own.mockResolvedValue({ status: 'credentials_saved' });
  site.mockResolvedValue({ status: 'credentials_saved' });
});

describe('CredentialsStep', () => {
  it('asks for the credentials of the visitor', async () => {
    const onNext = vi.fn();
    render(<CredentialsStep siteCredentials={false} onNext={onNext} />);
    expect(screen.queryByRole('button', { name: 'Go on without my own' })).not.toBeInTheDocument();

    await userEvent.type(screen.getByLabelText('API ID'), '4242');
    await userEvent.type(screen.getByLabelText('API Hash'), ' abc ');
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }));

    expect(own).toHaveBeenCalledWith(4242, 'abc');
    expect(onNext).toHaveBeenCalledOnce();
  });

  it('goes on without them where the site offers its own', async () => {
    const onNext = vi.fn();
    render(<CredentialsStep siteCredentials onNext={onNext} />);

    await userEvent.click(screen.getByRole('button', { name: 'Go on without my own' }));

    expect(site).toHaveBeenCalledOnce();
    expect(onNext).toHaveBeenCalledOnce();
  });

  it('stays on the page when the server refuses', async () => {
    site.mockRejectedValue(new ApiError(503, 'Server is full'));
    const onNext = vi.fn();
    render(<CredentialsStep siteCredentials onNext={onNext} />);

    await userEvent.click(screen.getByRole('button', { name: 'Go on without my own' }));

    expect(await screen.findByText('Server is full')).toBeInTheDocument();
    expect(onNext).not.toHaveBeenCalled();
  });
});
