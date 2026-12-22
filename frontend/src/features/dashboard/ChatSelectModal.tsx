import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import ChatPicker from './ChatPicker';
import type { AccountKey, ChatInfo } from '../../types/api';

interface ChatSelectModalProps {
  open: boolean;
  onClose: () => void;
  onSelect: (chat: ChatInfo) => void;
  account: AccountKey;
  selected: ChatInfo | null;
}

/** Picks the existing chat a transfer goes to. */
export default function ChatSelectModal({ open, onClose, onSelect, account, selected }: ChatSelectModalProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState<ChatInfo | null>(null);

  useEffect(() => {
    if (open) dialogRef.current?.showModal();
    else dialogRef.current?.close();
  }, [open]);

  /** Every way out of the dialog forgets the unconfirmed pick, so it opens clean next time. */
  function close() {
    setPending(null);
    onClose();
  }

  const shown = pending ?? selected;

  return (
    <dialog ref={dialogRef} className="modal modal-bottom sm:modal-middle" onClose={close}>
      <div className="modal-box h-[70vh] max-w-2xl flex flex-col p-0">
        <div className="flex items-center justify-between px-4 py-3 border-b border-base-300">
          <h3 className="font-bold text-lg">{t('builder.chooseTarget')}</h3>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-circle"
            aria-label={t('common.close')}
            onClick={close}
          >
            ✕
          </button>
        </div>

        <div className="flex-1 min-h-0">
          {open && (
            <ChatPicker
              account={account}
              selected={shown ? [shown] : []}
              onChange={([chat]) => setPending(chat ?? null)}
              postableOnly
            />
          )}
        </div>

        <div className="flex justify-end gap-2 px-4 py-3 border-t border-base-300">
          <button type="button" className="btn btn-ghost btn-sm" onClick={close}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={!pending}
            onClick={() => {
              if (pending) onSelect(pending);
              close();
            }}
          >
            {t('builder.select')}
          </button>
        </div>
      </div>
      <form method="dialog" className="modal-backdrop">
        <button type="submit">{t('common.close')}</button>
      </form>
    </dialog>
  );
}
