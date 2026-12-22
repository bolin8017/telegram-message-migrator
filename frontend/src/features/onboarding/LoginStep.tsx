import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { sendCode, submitCode, submit2FA } from '../../api/auth';
import { ApiError } from '../../api/client';
import { forgetAccountData } from '../../hooks/useChats';
import { useAuthStore } from '../../stores/authStore';
import FloodWaitTimer from '../../components/FloodWaitTimer';
import QrLogin from './QrLogin';
import type { AccountInfo, AccountKey } from '../../types/api';

type LoginPhase = 'phone' | 'qr' | 'code' | '2fa';

interface LoginStepProps {
  account: AccountKey;
  onNext: () => void;
  /** Multi-user wizard only: go back to the API credentials step. */
  onChangeCredentials?: () => void;
}

const ACCOUNT_LABELS = {
  account_a: 'login.accountA',
  account_b: 'login.accountB',
} as const;

export default function LoginStep({ account, onNext, onChangeCredentials }: LoginStepProps) {
  const { t } = useTranslation();
  const [phase, setPhase] = useState<LoginPhase>('phone');
  const [phone, setPhone] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [floodWaitSeconds, setFloodWaitSeconds] = useState<number | null>(null);

  const setAccount = useAuthStore((s) => s.setAccount);
  const queryClient = useQueryClient();

  /** Show what went wrong. Returns the ApiError so callers can react to its status. */
  function reportError(err: unknown): ApiError | null {
    if (!(err instanceof ApiError)) {
      setError(t('common.unexpectedError'));
      return null;
    }
    if (err.status === 429 && err.waitSeconds) {
      setFloodWaitSeconds(err.waitSeconds);
    } else if (err.status === 429) {
      setError(t('login.tooManyAttempts'));
    } else {
      // The server's own message says which input was wrong (phone number,
      // code, password, or the API credentials).
      setError(err.detail);
    }
    return err;
  }

  /** Request a login code; used for the first request and for "Resend code". */
  async function requestCode(isResend: boolean) {
    setError(null);
    setNotice(null);
    setLoading(true);
    try {
      await sendCode(account, phone);
      setCode('');
      setPhase('code');
      if (isResend) setNotice(t('login.resent'));
    } catch (err) {
      reportError(err);
    } finally {
      setLoading(false);
    }
  }

  function handleSendCode(e: React.FormEvent) {
    e.preventDefault();
    void requestCode(false);
  }

  function chooseWay(way: 'phone' | 'qr') {
    setError(null);
    setNotice(null);
    setPhase(way);
  }

  function finish(user: AccountInfo) {
    forgetAccountData(queryClient, account);
    setAccount(account, user);
    onNext();
  }

  function backToPhone() {
    setError(null);
    setNotice(null);
    setCode('');
    setPassword('');
    setPhase('phone');
  }

  async function handleSubmitCode(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setLoading(true);
    try {
      const result = await submitCode(account, code);
      if (result.status === '2fa_required') {
        setPhase('2fa');
      } else if (result.status === 'success' && result.user) {
        finish(result.user);
      }
    } catch (err) {
      // 400: the login in progress expired or is gone; a new code is needed.
      if (reportError(err)?.status === 400) setPhase('phone');
    } finally {
      setLoading(false);
    }
  }

  async function handleSubmit2FA(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setLoading(true);
    try {
      const result = await submit2FA(account, password);
      if (result.status === 'success' && result.user) {
        finish(result.user);
      }
    } catch (err) {
      if (reportError(err)?.status === 400) setPhase('phone');
    } finally {
      setLoading(false);
    }
  }

  if (floodWaitSeconds !== null) {
    return (
      <div className="space-y-6">
        <div>
          <h2 className="text-2xl font-bold">{t('login.title', { account: t(ACCOUNT_LABELS[account]) })}</h2>
        </div>
        <FloodWaitTimer
          seconds={floodWaitSeconds}
          onExpire={() => setFloodWaitSeconds(null)}
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold">{t('login.title', { account: t(ACCOUNT_LABELS[account]) })}</h2>
        <p className="mt-1 text-base-content/70">
          {phase === 'phone' && t('login.enterPhone')}
          {phase === 'qr' && t('login.enterQr')}
          {phase === 'code' && t('login.enterCode')}
          {phase === '2fa' && t('login.enterPassword')}
        </p>
      </div>

      {(phase === 'phone' || phase === 'qr') && (
        <div role="tablist" className="tabs tabs-box w-fit">
          {(['phone', 'qr'] as const).map((way) => (
            <button
              key={way}
              type="button"
              role="tab"
              aria-selected={phase === way}
              className={`tab ${phase === way ? 'tab-active' : ''}`}
              disabled={loading}
              onClick={() => chooseWay(way)}
            >
              {t(way === 'phone' ? 'login.byPhone' : 'login.byQr')}
            </button>
          ))}
        </div>
      )}

      {error && (
        <div className="alert alert-error">
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div className="alert alert-info">
          <span>{notice}</span>
        </div>
      )}

      {phase === 'phone' && (
        <form onSubmit={handleSendCode} className="space-y-4">
          <div className="flex flex-col gap-1.5">
            <label className="label" htmlFor={`phone-${account}`}>
              <span className="text-sm text-base-content">{t('login.phone')}</span>
            </label>
            <input
              id={`phone-${account}`}
              type="tel"
              inputMode="tel"
              className="input w-full"
              placeholder="+1234567890"
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              disabled={loading}
              required
            />
          </div>
          <div className="card-actions justify-between items-center pt-2">
            {onChangeCredentials ? (
              <button type="button" className="btn btn-ghost btn-sm" onClick={onChangeCredentials} disabled={loading}>
                {t('login.changeCredentials')}
              </button>
            ) : (
              <span />
            )}
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              {t('login.sendCode')}
            </button>
          </div>
        </form>
      )}

      {phase === 'qr' && (
        <QrLogin
          account={account}
          onStart={() => setError(null)}
          onDone={finish}
          onPassword={() => setPhase('2fa')}
          onError={reportError}
        />
      )}

      {phase === 'code' && (
        <form onSubmit={handleSubmitCode} className="space-y-4">
          <div className="flex flex-col gap-1.5">
            <label className="label" htmlFor={`code-${account}`}>
              <span className="text-sm text-base-content">{t('login.code')}</span>
            </label>
            <input
              id={`code-${account}`}
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              className="input w-full"
              placeholder="123456"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              disabled={loading}
              required
            />
          </div>
          <p className="text-sm text-base-content/60">{t('login.codeSentTo', { phone })}</p>
          <div className="card-actions justify-between items-center pt-2">
            <div className="flex gap-1">
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => void requestCode(true)} disabled={loading}>
                {t('login.resend')}
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={backToPhone} disabled={loading}>
                {t('login.otherNumber')}
              </button>
            </div>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              {t('login.verifyCode')}
            </button>
          </div>
        </form>
      )}

      {phase === '2fa' && (
        <form onSubmit={handleSubmit2FA} className="space-y-4">
          <div className="flex flex-col gap-1.5">
            <label className="label" htmlFor={`password-${account}`}>
              <span className="text-sm text-base-content">{t('login.password')}</span>
            </label>
            <input
              id={`password-${account}`}
              type="password"
              className="input w-full"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={loading}
              required
            />
          </div>
          <div className="card-actions justify-between items-center pt-2">
            <button type="button" className="btn btn-ghost btn-sm" onClick={backToPhone} disabled={loading}>
              {t('login.startOver')}
            </button>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              {t('login.submitPassword')}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
