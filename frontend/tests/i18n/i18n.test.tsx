import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import i18n, { initialLanguage } from '../../src/i18n';
import en from '../../src/i18n/en';
import zhTW from '../../src/i18n/zh-TW';
import { serverText } from '../../src/i18n/serverText';
import { describeTransferDuration, formatDuration } from '../../src/utils/duration';
import LanguageSelect from '../../src/components/LanguageSelect';

function flatten(texts: object, prefix = ''): Record<string, string> {
  return Object.fromEntries(
    Object.entries(texts).flatMap(([key, value]) =>
      typeof value === 'string' ? [[prefix + key, value]] : Object.entries(flatten(value, `${prefix}${key}.`)),
    ),
  );
}

const values = (text: string) => [...text.matchAll(/\{\{(\w+)|<(\w+)>/g)].map((m) => m[1] ?? m[2]).sort();

afterEach(() => vi.unstubAllGlobals());

describe('the Chinese texts', () => {
  const english = flatten(en);
  const chinese = flatten(zhTW);

  it('use the same values and tags as the English ones', () => {
    const different = Object.keys(chinese).filter(
      (key) => values(chinese[key]!).join() !== values(english[key]!).join(),
    );
    expect(different).toEqual([]);
  });
});

describe('initialLanguage', () => {
  const storage = (stored: string | null) => ({ getItem: () => stored, setItem: vi.fn() });

  it.each([
    [['zh-TW', 'en'], 'zh-TW'],
    [['zh-Hant-HK'], 'zh-TW'],
    [['ja', 'en-US'], 'en'],
    [['fr'], 'en'],
  ])('picks a language for %j', (languages, expected) => {
    vi.stubGlobal('localStorage', storage(null));
    vi.stubGlobal('navigator', { languages });
    expect(initialLanguage()).toBe(expected);
  });

  it('prefers what the reader chose', () => {
    vi.stubGlobal('localStorage', storage('en'));
    vi.stubGlobal('navigator', { languages: ['zh-TW'] });
    expect(initialLanguage()).toBe('en');
  });
});

describe('serverText', () => {
  it('leaves the text alone in English', () => {
    expect(serverText('Chat not found.')).toBe('Chat not found.');
  });

  it('translates known texts, also with values in them, and shows others as they are', async () => {
    await i18n.changeLanguage('zh-TW');
    expect(serverText('Chat not found.')).toBe('找不到聊天室。');
    expect(serverText('Poll cannot be copied')).toBe('無法複製投票');
    expect(serverText('File too large (2.31 GB, limit 2 GB)')).toBe('檔案太大（2.31 GB，上限 2 GB）');
    expect(serverText('Something new')).toBe('Something new');
  });
});

describe('in Chinese', () => {
  it('describes how long a transfer takes', async () => {
    await i18n.changeLanguage('zh-TW');
    const pace = {
      daily_cap: 1500,
      session_days: 7,
      max_messages: null,
      seconds_per_message: { forward: 4.5, copy: 4.95 },
    };

    expect(formatDuration(86400 + 5 * 3600)).toBe('1 天 5 小時');
    expect(describeTransferDuration(5800, 'forward', pace)).toBe(
      '每天最多傳送 1,500 則訊息，所以大約需要 3 天 1 小時。' +
        '達到每天上限後會等到隔天再自動繼續。如果伺服器重新啟動，要回到這個頁面按下「繼續」。' +
        '超過 7 天沒有打開這個網站，搬家就會中止。',
    );
  });

  it('switches when the reader picks the language, and remembers it', async () => {
    const setItem = vi.fn();
    vi.stubGlobal('localStorage', { getItem: () => null, setItem });
    render(<LanguageSelect />);

    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Language' }), '繁體中文');

    expect(screen.getByRole('combobox', { name: '語言' })).toHaveValue('zh-TW');
    expect(setItem).toHaveBeenCalledWith('language', 'zh-TW');
    expect(document.documentElement.lang).toBe('zh-TW');
  });
});
