import { apiFetch } from './client';
import type { AccountKey, AuthStatusResponse, AccountInfo } from '../types/api';

export async function getAuthStatus() {
  return apiFetch<AuthStatusResponse>('/api/auth/status');
}

export async function sendCode(account: AccountKey, phone: string) {
  return apiFetch<{ status: string }>(`/api/auth/send-code/${account}`, {
    method: 'POST',
    body: JSON.stringify({ phone }),
  });
}

export async function submitCode(account: AccountKey, code: string) {
  return apiFetch<{ status: string; user?: AccountInfo }>(
    `/api/auth/submit-code/${account}`,
    { method: 'POST', body: JSON.stringify({ code }) },
  );
}

export async function submit2FA(account: AccountKey, password: string) {
  return apiFetch<{ status: string; user?: AccountInfo }>(
    `/api/auth/submit-2fa/${account}`,
    { method: 'POST', body: JSON.stringify({ password }) },
  );
}

interface QrLoginStatus {
  status: 'waiting' | '2fa_required' | 'success';
  /** What the QR code says, while waiting. It changes about every 30 seconds. */
  url?: string;
  user?: AccountInfo | null;
}

export async function startQrLogin(account: AccountKey) {
  return apiFetch<QrLoginStatus>(`/api/auth/qr/${account}`, { method: 'POST' });
}

/** Has the code been scanned? Completes the login if so. */
export async function checkQrLogin(account: AccountKey) {
  return apiFetch<QrLoginStatus>(`/api/auth/qr/${account}/check`, { method: 'POST' });
}

export async function logout(account: AccountKey) {
  return apiFetch<{ status: string }>(`/api/auth/logout/${account}`, {
    method: 'POST',
  });
}
