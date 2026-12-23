import catalog from './zh-TW.json';

type Words = Record<string, string>;
const lookup = (words: Words, value: string) =>
    Object.hasOwn(words, value) ? words[value] : undefined;
export const unknown = '尚未取得';
const blank = (value: unknown) => value == null || value === '';

export function safeCode(value: unknown): string | undefined {
    if (typeof value !== 'string') return undefined;
    const code = value.trim().split(':', 1)[0];
    return /^(?:[a-z][a-z0-9_.-]{0,79}|HTTP [1-5]\d\d)$/i.test(code) ? code : undefined;
}

function missingCode(label: string, value: unknown): string {
    const code = safeCode(value);
    return code ? label + '（代碼：' + code + '）' : label;
}

export function stateText(value: unknown): string {
    if (blank(value)) return unknown;
    const key = String(value);
    return lookup(catalog.states, key.toUpperCase()) ?? lookup(catalog.reasons, key)
        ?? missingCode('狀態未知', value);
}

export function reasonText(value: unknown): string {
    if (blank(value)) return unknown;
    const key = String(value);
    const [prefix, ...rest] = key.split(':');
    if (prefix === 'safe_stop' && rest.length) return '安全停止 · ' + reasonText(rest.join(':').trim());
    return lookup(catalog.reasons, key) ?? lookup(catalog.reasons, prefix)
        ?? lookup(catalog.states, key.toUpperCase()) ?? missingCode('原因未知', value);
}

export const reasonList = (values: unknown, empty: string) =>
    Array.isArray(values) && values.length ? values.map(reasonText).join('／') : empty;
export const labelText = (value: unknown) =>
    blank(value) ? unknown : lookup(catalog.labels, String(value)) ?? lookup(catalog.labels, String(value).toLowerCase()) ?? missingCode('類別未知', value);
export const marketText = (value: unknown) =>
    blank(value) ? unknown : lookup(catalog.labels, String(value)) ?? stateText(value);
export const coverageText = (value: unknown) =>
    blank(value) ? unknown : lookup(catalog.coverage, String(value)) ?? stateText(value);
export const eventText = (value: unknown) =>
    blank(value) ? unknown : lookup(catalog.events, String(value)) ?? lookup(catalog.labels, String(value)) ?? reasonText(value);
export const stageText = (value: unknown) =>
    blank(value) ? unknown : lookup(catalog.stages, String(value)) ?? missingCode('階段未知', value);
export const sessionCountLabel = (value: string) => {
    const [date, session] = value.split('/');
    return session ? date + ' ' + labelText(session) : labelText(value);
};

export class DisplayError extends Error {}
export function errorText(error: unknown): string {
    return reasonText(error instanceof DisplayError ? error.message : 'network_error');
}

export async function readResponse(response: Response) {
    let data;
    try {
        data = await response.json();
    } catch (error) {
        if (error instanceof Error && error.name === 'AbortError') throw error;
        throw new DisplayError(response.ok ? 'invalid_response' : 'HTTP ' + response.status);
    }
    if (!response.ok) {
        throw new DisplayError(safeCode(data?.error) ? data.error : 'HTTP ' + response.status);
    }
    return data;
}

export function sourceText(value: unknown) {
    if (typeof value === 'string' && /^20\d{2}\.pdf$/.test(value)) return value.slice(0, 4) + ' 年期交所行事曆';
    return labelText(value);
}

