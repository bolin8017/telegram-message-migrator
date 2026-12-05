import { useState } from 'react';
import { sendCode, submitCode, submit2FA } from '../../api/auth';
import { ApiError } from '../../api/client';
import { useAuthStore } from '../../stores/authStore';
import FloodWaitTimer from '../../components/FloodWaitTimer';
import type { AccountKey } from '../../types/api';

type LoginPhase = 'phone' | 'code' | '2fa';

interface LoginStepProps {
  account: AccountKey;
  onNext: () => void;
  /** Multi-user wizard only: go back to the API credentials step. */
  onChangeCredentials?: () => void;
}

const RATE_LIMITED = 'Too many attempts. Please wait a few minutes and try again.';
const UNEXPECTED = 'An unexpected error occurred. Please try again.';

const ACCOUNT_LABELS: Record<AccountKey, string> = {
  account_a: 'Account A (Source)',
  account_b: 'Account B (Destination)',
};

export default function LoginStep({ account, onNext, onChangeCredentials }: LoginStepProps) {
  const [phase, setPhase] = useState<LoginPhase>('phone');
  const [phone, setPhone] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [floodWaitSeconds, setFloodWaitSeconds] = useState<number | null>(null);

  const setAccount = useAuthStore((s) => s.setAccount);

  /** Show what went wrong. Returns the ApiError so callers can react to its status. */
  function reportError(err: unknown): ApiError | null {
    if (!(err instanceof ApiError)) {
      setError(UNEXPECTED);
      return null;
    }
    if (err.status === 429 && err.waitSeconds) {
      setFloodWaitSeconds(err.waitSeconds);
    } else if (err.status === 429) {
      setError(RATE_LIMITED);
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
      if (isResend) setNotice('A new code was sent. Codes sent earlier no longer work.');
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
        setAccount(account, result.user);
        onNext();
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
        setAccount(account, result.user);
        onNext();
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
          <h2 className="text-2xl font-bold">Login — {ACCOUNT_LABELS[account]}</h2>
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
        <h2 className="text-2xl font-bold">Login — {ACCOUNT_LABELS[account]}</h2>
        <p className="mt-1 text-base-content/70">
          {phase === 'phone' && 'Enter the phone number for this Telegram account.'}
          {phase === 'code' && 'Enter the code sent to your Telegram app.'}
          {phase === '2fa' && 'Enter your two-factor authentication password.'}
        </p>
      </div>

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
              <span className="text-sm text-base-content">Phone Number</span>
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
                Change API credentials
              </button>
            ) : (
              <span />
            )}
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              Send Code
            </button>
          </div>
        </form>
      )}

      {phase === 'code' && (
        <form onSubmit={handleSubmitCode} className="space-y-4">
          <div className="flex flex-col gap-1.5">
            <label className="label" htmlFor={`code-${account}`}>
              <span className="text-sm text-base-content">Verification Code</span>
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
          <p className="text-sm text-base-content/60">Code sent to {phone}.</p>
          <div className="card-actions justify-between items-center pt-2">
            <div className="flex gap-1">
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => void requestCode(true)} disabled={loading}>
                Resend code
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={backToPhone} disabled={loading}>
                Use a different number
              </button>
            </div>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              Verify Code
            </button>
          </div>
        </form>
      )}

      {phase === '2fa' && (
        <form onSubmit={handleSubmit2FA} className="space-y-4">
          <div className="flex flex-col gap-1.5">
            <label className="label" htmlFor={`password-${account}`}>
              <span className="text-sm text-base-content">2FA Password</span>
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
              Start over
            </button>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading && <span className="loading loading-spinner loading-sm" />}
              Submit Password
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
