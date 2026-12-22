import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { useAuthStore } from '../../stores/authStore';

export default function CompleteStep() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const accountA = useAuthStore((s) => s.accountA);
  const accountB = useAuthStore((s) => s.accountB);

  return (
    <div className="space-y-6">
      <div className="text-center">
        <h2 className="text-2xl font-bold">{t('complete.title')}</h2>
        <p className="mt-2 text-base-content/70">
          {t('complete.subtitle')}
        </p>
      </div>

      <div className="divider" />

      <div className="space-y-3">
        {accountA && (
          <p className="text-success">
            &#10003; {accountA.name} ({accountA.phone}) · {t('login.accountA')}
          </p>
        )}
        {accountB && (
          <p className="text-success">
            &#10003; {accountB.name} ({accountB.phone}) · {t('login.accountB')}
          </p>
        )}
      </div>

      <div className="card-actions justify-end pt-4">
        <button className="btn btn-primary" onClick={() => navigate('/dashboard')}>
          {t('complete.toDashboard')}
        </button>
      </div>
    </div>
  );
}
