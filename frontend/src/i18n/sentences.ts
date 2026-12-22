import i18n from 'i18next';

/** One paragraph from several sentences: Chinese puts no space between them. */
export function joinSentences(...sentences: string[]): string {
  return sentences.join(i18n.language === 'zh-TW' ? '' : ' ');
}
