import { useTranslation } from 'react-i18next';

interface WelcomeStepProps {
  onNext: () => void;
  /** Hosted instance: visitors bring their own API credentials. */
  needsCredentials: boolean;
}

export default function WelcomeStep({ onNext, needsCredentials }: WelcomeStepProps) {
  const { t } = useTranslation();
  const needs = [
    { what: t('welcome.accounts'), why: t('welcome.accountsWhy') },
    ...(needsCredentials ? [{ what: t('welcome.credentials'), why: t('welcome.credentialsWhy') }] : []),
    { what: t('welcome.phone'), why: t('welcome.phoneWhy') },
  ];

  return (
    <div className="space-y-6">
      <div className="text-center">
        <h2 className="text-2xl font-bold">{t('welcome.title')}</h2>
        <p className="mt-2 text-base-content/70">{t('welcome.subtitle')}</p>
      </div>

      <div className="divider" />

      <div>
        <h3 className="text-lg font-semibold mb-3">{t('welcome.needTitle')}</h3>
        <ul className="space-y-3">
          {needs.map(({ what, why }, i) => (
            <li key={what} className="flex items-start gap-3">
              <span className="badge badge-primary badge-sm mt-1">{i + 1}</span>
              <div>
                <p className="font-semibold">{what}</p>
                <p className="text-sm text-base-content/70">{why}</p>
              </div>
            </li>
          ))}
        </ul>
      </div>

      <div className="card-actions justify-end pt-4">
        <button className="btn btn-primary" onClick={onNext}>
          {t('welcome.start')}
        </button>
      </div>
    </div>
  );
}
