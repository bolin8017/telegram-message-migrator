import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { formatDuration, transferSeconds } from '../../utils/duration';

// As the server paces forwarded messages (app/rate_limiter.py).
export const DAILY_CAP = 1500;
const SECONDS_PER_MESSAGE = 4.5;

const AMOUNTS = [100, 500, 1000, 2500, 5000, 10_000, 25_000, 50_000];

export default function PaceEstimate() {
  const { t } = useTranslation();
  const id = useId();
  const [step, setStep] = useState(2);
  const count = AMOUNTS[step]!;
  const messages = t('landing.pace.messages', { count });
  const duration = formatDuration(transferSeconds(count, DAILY_CAP, SECONDS_PER_MESSAGE));

  return (
    <div className="rounded-box bg-base-100 border border-base-300 p-6">
      <label htmlFor={id} className="text-sm text-base-content/70">
        {t('landing.pace.slider')}
      </label>
      <input
        id={id}
        type="range"
        className="range range-primary range-sm mt-3 w-full"
        min={0}
        max={AMOUNTS.length - 1}
        value={step}
        aria-valuetext={messages}
        onChange={(e) => setStep(Number(e.target.value))}
      />
      <p className="mt-4 text-lg" aria-live="polite">
        <span className="block font-semibold">{messages}</span>
        <span className="block text-2xl font-bold">{t('landing.pace.take', { duration })}</span>
      </p>
    </div>
  );
}
