import { apiFetch } from './client';

export interface SetupMode {
  single_user_mode: boolean;
  /** Visitors may use the API credentials of this site. */
  site_credentials: boolean;
}

export async function getSetupMode() {
  return apiFetch<SetupMode>('/api/setup/mode');
}

export async function acceptSiteCredentials() {
  return apiFetch<{ status: string }>('/api/setup/site-credentials', { method: 'POST' });
}

export async function setupCredentials(apiId: number, apiHash: string) {
  return apiFetch<{ status: string }>('/api/setup/credentials', {
    method: 'POST',
    body: JSON.stringify({ api_id: apiId, api_hash: apiHash }),
  });
}
