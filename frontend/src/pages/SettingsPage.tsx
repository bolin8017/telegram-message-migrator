import { useTranslation } from 'react-i18next';
import SettingsPanel from '../features/settings/SettingsPanel';

export default function SettingsPage() {
  const { t } = useTranslation();
  return (
    <div className="max-w-2xl mx-auto p-4">
      <h1 className="text-2xl font-bold mb-6">{t('settings.title')}</h1>
      <SettingsPanel />
    </div>
  );
}
