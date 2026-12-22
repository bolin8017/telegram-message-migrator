import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import LanguageSelect from '../components/LanguageSelect';
import ThemeToggle from '../components/ThemeToggle';
import MoveDemo from '../features/landing/MoveDemo';
import PaceEstimate, { DAILY_CAP } from '../features/landing/PaceEstimate';

const REPO = 'https://github.com/bolin8017/telegram-message-migrator';
const CHANGE_NUMBER = 'https://telegram.org/faq#q-how-do-i-change-my-phone-number';
const EXPORT = 'https://telegram.org/blog/export-and-more';

const SELF_HOST = [
  `git clone ${REPO}.git`,
  'cd telegram-message-migrator',
  'cp .env.example .env',
  'docker compose up -d',
];

function OutLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="link link-primary">
      {children}
    </a>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mx-auto max-w-6xl px-6 py-12 lg:grid lg:grid-cols-[1fr_2fr] lg:gap-12">
      <h2 className="text-2xl font-bold max-lg:mb-6">{title}</h2>
      <div>{children}</div>
    </section>
  );
}

export default function LandingPage() {
  const { t } = useTranslation();
  const pageTitle = t('landing.pageTitle');
  useEffect(() => {
    const before = document.title;
    document.title = pageTitle;
    return () => {
      document.title = before;
    };
  }, [pageTitle]);

  const needs = [
    {
      when: t('landing.need.changeWhen'),
      then: t('landing.need.changeThen'),
      link: <OutLink href={CHANGE_NUMBER}>{t('landing.need.changeLink')}</OutLink>,
    },
    { when: t('landing.need.moveWhen'), then: t('landing.need.moveThen') },
    {
      when: t('landing.need.exportWhen'),
      then: t('landing.need.exportThen'),
      link: <OutLink href={EXPORT}>{t('landing.need.exportLink')}</OutLink>,
    },
  ];

  return (
    <div className="min-h-screen bg-base-200">
      <header className="mx-auto flex max-w-6xl items-center justify-between gap-2 px-6 py-4">
        <span className="font-bold">TG Migrator</span>
        <div className="flex items-center gap-1">
          <a href={REPO} target="_blank" rel="noopener noreferrer" className="btn btn-ghost btn-sm max-sm:hidden">
            {t('landing.source')}
          </a>
          <LanguageSelect />
          <ThemeToggle />
        </div>
      </header>

      <main>
        <section className="mx-auto grid max-w-6xl gap-10 px-6 py-10 lg:grid-cols-[5fr_6fr] lg:items-center lg:py-20">
          <div>
            <h1 className="text-4xl font-bold leading-tight text-balance break-keep sm:text-5xl">{t('landing.title')}</h1>
            <p className="mt-5 max-w-prose text-lg text-base-content/80">{t('landing.lead')}</p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Link to="/onboarding" className="btn btn-primary btn-lg">
                {t('landing.start')}
              </Link>
              <a href="#run-your-own" className="btn btn-ghost btn-lg">
                {t('landing.own.title')}
              </a>
            </div>
          </div>
          <MoveDemo />
        </section>

        <Section title={t('landing.need.title')}>
          <dl className="space-y-6">
            {needs.map(({ when, then, link }) => (
              <div key={when}>
                <dt className="font-semibold">{when}</dt>
                <dd className="mt-1 text-base-content/80">
                  {then} {link}
                </dd>
              </div>
            ))}
          </dl>
        </Section>

        <Section title={t('landing.along.title')}>
          <ul className="list-disc space-y-2 pl-5 marker:text-primary">
            {(['text', 'media', 'albums', 'order', 'later'] as const).map((key) => (
              <li key={key}>{t(`landing.along.yes.${key}`)}</li>
            ))}
          </ul>
          <h3 className="mt-8 mb-3 font-semibold">{t('landing.along.noTitle')}</h3>
          <ul className="list-disc space-y-2 pl-5 text-base-content/80 marker:text-base-content/40">
            {(['members', 'dates', 'secret', 'contacts'] as const).map((key) => (
              <li key={key}>{t(`landing.along.no.${key}`)}</li>
            ))}
          </ul>
        </Section>

        <Section title={t('landing.pace.title')}>
          <p className="mb-6 text-base-content/80">{t('landing.pace.why', { cap: DAILY_CAP })}</p>
          <PaceEstimate />
        </Section>

        <Section title={t('landing.trust.title')}>
          <div className="space-y-4 text-base-content/80">
            <p>{t('landing.trust.login')}</p>
            <p>{t('landing.trust.stored')}</p>
            <p>{t('landing.trust.gone', { days: 7 })}</p>
            <p>{t('landing.trust.own')}</p>
          </div>
        </Section>

        <div id="run-your-own">
          <Section title={t('landing.own.title')}>
            <p className="mb-4 text-base-content/80">{t('landing.own.text')}</p>
            <pre className="overflow-x-auto rounded-box bg-neutral p-5 text-sm text-neutral-content">
              <code>{SELF_HOST.join('\n')}</code>
            </pre>
          </Section>
        </div>

        <Section title={t('landing.faq.title')}>
          <div className="divide-y divide-base-300 border-y border-base-300">
            {(['cost', 'notice', 'risk', 'keys'] as const).map((key) => (
              <details key={key} className="group py-3">
                <summary className="cursor-pointer font-semibold">{t(`landing.faq.${key}Q`)}</summary>
                <p className="mt-2 text-base-content/80">{t(`landing.faq.${key}A`)}</p>
              </details>
            ))}
          </div>
        </Section>
      </main>

      <footer className="mx-auto max-w-6xl px-6 py-10 text-sm text-base-content/70">
        <a href={REPO} target="_blank" rel="noopener noreferrer" className="link link-hover">
          {t('landing.source')}
        </a>
      </footer>
    </div>
  );
}
