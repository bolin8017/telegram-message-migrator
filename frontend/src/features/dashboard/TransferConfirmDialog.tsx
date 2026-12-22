import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { joinSentences } from '../../i18n/sentences';

export interface SummaryLine {
  label: string;
  value: string;
}

interface TransferConfirmDialogProps {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void;
  lines: SummaryLine[];
  /** How many messages, and how long they take. */
  estimate: string[];
  startLabel: string;
  isPending: boolean;
  error: string | null;
}

export default function TransferConfirmDialog({
  open,
  onClose,
  onConfirm,
  lines,
  estimate,
  startLabel,
  isPending,
  error,
}: TransferConfirmDialogProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    if (open) dialogRef.current?.showModal();
    else dialogRef.current?.close();
  }, [open]);

  return (
    <dialog ref={dialogRef} className="modal" onClose={onClose}>
      <div className="modal-box">
        <h3 className="font-bold text-lg">{t('confirm.title')}</h3>
        <dl className="py-4 grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-sm">
          {lines.map(({ label, value }) => (
            <div key={label} className="contents">
              <dt className="font-medium whitespace-nowrap">{label}</dt>
              <dd className="break-words min-w-0">{value}</dd>
            </div>
          ))}
        </dl>
        {estimate.length > 0 && (
          <div className="rounded-box bg-base-200 p-3 text-sm space-y-1">
            {estimate.map((sentence, i) => (
              <p key={sentence} className={i === 0 ? 'font-semibold' : ''}>
                {sentence}
              </p>
            ))}
          </div>
        )}
        <p className="mt-3 text-sm text-base-content/60">
          {joinSentences(t('confirm.againNote'), t('confirm.closePage'))}
        </p>

        {error && <div className="alert alert-error text-sm mt-3">{error}</div>}

        <div className="modal-action">
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={isPending}>
            {t('confirm.back')}
          </button>
          <button type="button" className="btn btn-primary" onClick={onConfirm} disabled={isPending}>
            {isPending && <span className="loading loading-spinner loading-sm" />}
            {startLabel}
          </button>
        </div>
      </div>
      <form method="dialog" className="modal-backdrop">
        <button type="submit">{t('common.close')}</button>
      </form>
    </dialog>
  );
}
