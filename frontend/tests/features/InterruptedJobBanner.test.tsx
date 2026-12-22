import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import InterruptedJobBanner from '../../src/features/dashboard/InterruptedJobBanner';
import * as transferApi from '../../src/api/transfer';
import { ApiError } from '../../src/api/client';

vi.mock('../../src/api/transfer');

const JOB = {
  job_id: 'old-job',
  source_chat_id: 1001,
  mode: 'forward',
  transferred_count: 900,
  total_messages: 1200,
  interrupted_at: '2026-12-05T04:00:00+00:00',
};

beforeEach(() => {
  vi.resetAllMocks();
});

describe('InterruptedJobBanner', () => {
  it('says what happened and how far the job got', () => {
    render(<InterruptedJobBanner job={JOB} onContinued={vi.fn()} onDiscarded={vi.fn()} />);

    expect(screen.getByText('A transfer was interrupted by a server restart')).toBeInTheDocument();
    expect(screen.getByText(/900 of 1,200 messages had been transferred/)).toBeInTheDocument();
  });

  it('does not invent a count for a job that was still reading the chat', () => {
    render(
      <InterruptedJobBanner
        job={{ ...JOB, transferred_count: 0, total_messages: 0 }}
        onContinued={vi.fn()}
        onDiscarded={vi.fn()}
      />,
    );

    expect(screen.getByText(/It had not transferred anything yet/)).toBeInTheDocument();
  });

  it('continues the job and hands over the new job id', async () => {
    vi.mocked(transferApi.continueInterruptedJob).mockResolvedValue({ job_id: 'new-job' });
    const onContinued = vi.fn();
    render(<InterruptedJobBanner job={JOB} onContinued={onContinued} onDiscarded={vi.fn()} />);

    await userEvent.click(screen.getByRole('button', { name: 'Continue' }));

    expect(transferApi.continueInterruptedJob).toHaveBeenCalledWith('old-job');
    expect(onContinued).toHaveBeenCalledWith({ job_id: 'new-job' });
  });

  it('discards the job', async () => {
    vi.mocked(transferApi.discardInterruptedJob).mockResolvedValue({ status: 'discarded' });
    const onDiscarded = vi.fn();
    render(<InterruptedJobBanner job={JOB} onContinued={vi.fn()} onDiscarded={onDiscarded} />);

    await userEvent.click(screen.getByRole('button', { name: 'Discard' }));

    expect(transferApi.discardInterruptedJob).toHaveBeenCalledWith('old-job');
    expect(onDiscarded).toHaveBeenCalled();
  });

  it('shows why the job could not be continued and stays on screen', async () => {
    vi.mocked(transferApi.continueInterruptedJob).mockRejectedValue(
      new ApiError(409, 'This transfer was started with different Telegram accounts than the ones logged in now'),
    );
    const onContinued = vi.fn();
    render(<InterruptedJobBanner job={JOB} onContinued={onContinued} onDiscarded={vi.fn()} />);

    await userEvent.click(screen.getByRole('button', { name: 'Continue' }));

    expect(await screen.findByText(/started with different Telegram accounts/)).toBeInTheDocument();
    expect(onContinued).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Discard' })).toBeEnabled();
  });

  it('offers the rest of a batch as one', async () => {
    vi.mocked(transferApi.continueInterruptedJob).mockResolvedValue({ batch_id: 'new-batch' });
    const onContinued = vi.fn();
    render(<InterruptedJobBanner job={{ ...JOB, chats_left: 4 }} onContinued={onContinued} onDiscarded={vi.fn()} />);

    expect(screen.getByText(/4 chats are not finished/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }));

    expect(onContinued).toHaveBeenCalledWith({ batch_id: 'new-batch' });
  });
});
