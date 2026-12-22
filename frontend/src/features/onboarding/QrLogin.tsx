import { useEffect, useEffectEvent, useState } from 'react';
import { QRCodeSVG } from 'qrcode.react';
import { useTranslation } from 'react-i18next';
import { checkQrLogin, startQrLogin } from '../../api/auth';
import { ApiError } from '../../api/client';
import type { AccountInfo, AccountKey } from '../../types/api';

const CHECK_EVERY_MS = 2000;

interface QrLoginProps {
  account: AccountKey;
  onStart: () => void;
  onDone: (user: AccountInfo) => void;
  /** Scanned, and the account has a two-step verification password. */
  onPassword: () => void;
  onError: (error: unknown) => void;
}

/** Shows a login code and keeps it valid until a Telegram app has scanned it. */
export default function QrLogin({ account, onStart, onDone, onPassword, onError }: QrLoginProps) {
  const { t } = useTranslation();
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [offline, setOffline] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const done = useEffectEvent(onDone);
  const password = useEffectEvent(onPassword);
  const error = useEffectEvent(onError);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;

    async function step(ask: typeof startQrLogin) {
      try {
        const answer = await ask(account);
        if (!active) return;
        if (answer.status === '2fa_required') return password();
        if (answer.status === 'success' && answer.user) return done(answer.user);
        if (answer.url) setUrl(answer.url);
        timer = setTimeout(() => void step(checkQrLogin), CHECK_EVERY_MS);
        setOffline(false);
      } catch (err) {
        if (!active) return;
        // Only the server's own answer ends the login. It goes on waiting for the
        // scan while this page cannot reach it, so keep asking.
        if (ask === checkQrLogin && !(err instanceof ApiError && err.status === 400)) {
          console.warn('Could not ask how the QR login stands:', err);
          setOffline(true);
          timer = setTimeout(() => void step(checkQrLogin), CHECK_EVERY_MS);
          return;
        }
        setFailed(true);
        error(err);
      }
    }

    void step(startQrLogin);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [account, attempt]);

  function startAgain() {
    onStart();
    setUrl(null);
    setFailed(false);
    setOffline(false);
    setAttempt(attempt + 1);
  }

  return (
    <div className="flex flex-col items-center gap-4">
      {failed ? (
        <button type="button" className="btn btn-primary" onClick={startAgain}>
          {t('login.qrAgain')}
        </button>
      ) : url ? (
        <QRCodeSVG value={url} size={224} marginSize={4} title={t('login.qrLabel')} className="rounded-box" />
      ) : (
        <span className="loading loading-spinner loading-lg" />
      )}
      {offline && !failed && (
        <p className="text-sm text-warning" role="status">
          {t('login.qrOffline')}
        </p>
      )}
      <p className="text-sm text-base-content/70">{t('login.qrSteps')}</p>
    </div>
  );
}
