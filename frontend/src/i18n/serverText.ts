import i18n from 'i18next';
import messages from './serverMessages.zh-TW.json';

/**
 * The server answers in English. This gives its messages in the reader's
 * language: exact texts first, then texts with a value in them, written with
 * {{0}}, {{1}}. A text without a translation is shown as it is.
 *
 * tests/test_server_messages.py fails when the server gains a text that
 * serverMessages.zh-TW.json lacks.
 */
const TRANSLATIONS: Record<string, Record<string, string>> = { 'zh-TW': messages };

function escape(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const patterns = Object.fromEntries(
  Object.entries(TRANSLATIONS).map(([language, table]) => [
    language,
    Object.entries(table)
      .filter(([text]) => text.includes('{{'))
      .map(([text, translation]) => ({
        regex: new RegExp(`^${text.split(/\{\{\d+\}\}/).map(escape).join('(.+?)')}$`),
        translation,
      })),
  ]),
);

export function serverText(text: string): string {
  const table = TRANSLATIONS[i18n.language];
  if (!table) return text;
  const exact = table[text];
  if (exact) return exact;
  for (const { regex, translation } of patterns[i18n.language] ?? []) {
    const match = regex.exec(text);
    if (match) return translation.replace(/\{\{(\d+)\}\}/g, (_, n) => serverText(match[Number(n) + 1] ?? ''));
  }
  return text;
}
