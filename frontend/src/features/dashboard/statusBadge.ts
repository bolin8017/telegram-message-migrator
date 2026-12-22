import type { TransferStatus } from '../../types/api';

export const STATUS_BADGE: Record<TransferStatus | 'continued', string> = {
  queued: 'badge-ghost',
  pending: 'badge-info',
  running: 'badge-info',
  paused: 'badge-warning',
  completed: 'badge-success',
  failed: 'badge-error',
  cancelled: 'badge-ghost',
  interrupted: 'badge-warning',
  continued: 'badge-ghost',
};
