import { useState } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { acceptSiteCredentials, setupCredentials } from '../../api/setup';
import { useAuthStore } from '../../stores/authStore';
import { ApiError } from '../../api/client';

interface CredentialsStepProps {
  /** The site offers its own credentials to visitors. */
  siteCredentials: boolean;
  onNext: () => void;
}

export default function CredentialsStep({ siteCredentials, onNext }: CredentialsStepProps) {
  const { t } = useTranslation();
  const [apiId, setApiId] = useState('');
  const [apiHash, setApiHash] = useState('');
  const [showHash, setShowHash] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setCredentialsReady = useAuthStore((s) => s.setCredentialsReady);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);

    const parsedId = Number(apiId);
    if (!Number.isInteger(parsedId) || parsedId <= 0) {
      setError(t('credentials.badId'));
      return;
    }
    if (!apiHash.trim()) {
      setError(t('credentials.badHash'));
      return;
    }

    await startSession(() => setupCredentials(parsedId, apiHash.trim()));
  }

  async function startSession(request: () => Promise<unknown>) {
    setError(null);
    setLoading(true);
    try {
      await request();
      setCredentialsReady(true);
      onNext();
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError(t('common.unexpectedError'));
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold">{t('credentials.title')}</h2>
        <p className="mt-1 text-base-content/70">{t('credentials.subtitle')}</p>
      </div>

      {siteCredentials && (
        <div className="rounded-box border border-base-300 p-4 space-y-3">
          <p>{t('credentials.siteText')}</p>
          <button
            type="button"
            className="btn btn-primary"
            disabled={loading}
            onClick={() => void startSession(acceptSiteCredentials)}
          >
            {t('credentials.useSite')}
          </button>
          <p className="pt-2 text-sm text-base-content/70">{t('credentials.orOwn')}</p>
        </div>
      )}

      <div className="rounded-box bg-base-200 p-4 space-y-3 text-sm">
        <h3 className="font-semibold text-base">{t('credentials.howTitle')}</h3>
        <ol className="list-decimal list-outside ml-5 space-y-2">
          {(['step1', 'step2', 'step3', 'step4'] as const).map((step) => (
            <li key={step}>
              <Trans
                i18nKey={`credentials.${step}`}
                components={{
                  b: <strong />,
                  site: (
                    <a
                      href="https://my.telegram.org"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="link link-primary font-semibold"
                    />
                  ),
                }}
              />
            </li>
          ))}
        </ol>
        <details>
          <summary className="cursor-pointer font-medium">{t('credentials.troubleTitle')}</summary>
          <p className="mt-1 text-base-content/70">{t('credentials.trouble')}</p>
        </details>
        <details>
          <summary className="cursor-pointer font-medium">{t('credentials.whyTitle')}</summary>
          <p className="mt-1 text-base-content/70">{t('credentials.why')}</p>
        </details>
      </div>

      {error && (
        <div className="alert alert-error">
          <span>{error}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="flex flex-col gap-1.5">
          <label className="label" htmlFor="api-id">
            <span className="text-sm text-base-content">{t('credentials.apiId')}</span>
          </label>
          <input
            id="api-id"
            type="number"
            className="input w-full"
            placeholder={t('credentials.idPlaceholder')}
            value={apiId}
            onChange={(e) => setApiId(e.target.value)}
            disabled={loading}
            required
          />
        </div>

        <div className="flex flex-col gap-1.5">
          <label className="label" htmlFor="api-hash">
            <span className="text-sm text-base-content">{t('credentials.apiHash')}</span>
          </label>
          <div className="join w-full">
            <input
              id="api-hash"
              type={showHash ? 'text' : 'password'}
              className="input join-item w-full"
              placeholder={t('credentials.hashPlaceholder')}
              value={apiHash}
              onChange={(e) => setApiHash(e.target.value)}
              disabled={loading}
              required
            />
            <button
              type="button"
              className="btn join-item"
              onClick={() => setShowHash(!showHash)}
            >
              {showHash ? t('credentials.hide') : t('credentials.show')}
            </button>
          </div>
        </div>

        <div className="card-actions justify-end pt-2">
          <button
            type="submit"
            className="btn btn-primary"
            disabled={loading}
          >
            {loading && <span className="loading loading-spinner loading-sm" />}
            {t('credentials.continue')}
          </button>
        </div>
      </form>
    </div>
  );
}
