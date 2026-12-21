/**
 * Product branding for the redesigned shell.
 *
 * The bundled catalog and most redesign copy modules still carry upstream "Hermes" wording in
 * every locale. Branding is applied when a translation is resolved (never to the source
 * dictionaries), so the classic shell keeps its wording verbatim while every redesigned surface
 * reads the custom product name.
 */

export const BRAND_NAME_EN = 'DechnicAuditor'
export const BRAND_NAME_ZH = '智能审'

export function isChineseLocale(locale: string): boolean {
  const normalized = locale.trim().toLowerCase().replace(/_/g, '-')

  return normalized === 'zh' || normalized.startsWith('zh-')
}

/** The product's display name in the given locale. */
export function brandName(locale: string): string {
  return isChineseLocale(locale) ? BRAND_NAME_ZH : BRAND_NAME_EN
}

/** The capabilities destination's display name in the given locale. */
export function brandMarketName(locale: string): string {
  return isChineseLocale(locale) ? `${BRAND_NAME_ZH}市场` : `${BRAND_NAME_EN} Market`
}

/** Brand one user-visible string. Lowercase `hermes` stays untouched: it is the CLI, paths and
 *  environment variables, not the product name. */
export function brandText(text: string, locale: string): string {
  if (!text.includes('Hermes')) {
    return text
  }

  if (isChineseLocale(locale)) {
    return text
      .replace(/\s*Hermes Market\s*/g, `${BRAND_NAME_ZH}市场`)
      .replace(/\s*Hermes Agent\s*/g, BRAND_NAME_ZH)
      .replace(/\s*Hermes Desktop\s*/g, `${BRAND_NAME_ZH}桌面版`)
      .replace(/\s*Hermes Portal\s*/g, BRAND_NAME_ZH)
      .replace(/\s*Hermes HUD\s*/g, `${BRAND_NAME_ZH} HUD`)
      .replace(/\s*Hermes\s*/g, BRAND_NAME_ZH)
  }

  return text
    .replaceAll('Hermes Market', `${BRAND_NAME_EN} Market`)
    .replaceAll('Hermes Agent', BRAND_NAME_EN)
    .replaceAll('Hermes Desktop', `${BRAND_NAME_EN} Desktop`)
    .replaceAll('Hermes Portal', BRAND_NAME_EN)
    .replaceAll('Hermes HUD', `${BRAND_NAME_EN} HUD`)
    .replaceAll('Hermes', BRAND_NAME_EN)
}

/** Brand a hardcoded (English-only) runtime message without eating the spaces around the
 *  upstream name, so sentences in non-Chinese locales stay grammatical. */
export function brandInline(text: string, locale: string): string {
  if (!text.includes('Hermes')) {
    return text
  }

  return text
    .replaceAll('Hermes Desktop', isChineseLocale(locale) ? `${BRAND_NAME_ZH}桌面版` : `${BRAND_NAME_EN} Desktop`)
    .replaceAll('Hermes', brandName(locale))
}

function brandLeaf<T>(value: T, locale: string): T {
  if (typeof value === 'string') {
    return brandText(value, locale) as T
  }

  if (typeof value === 'function') {
    const fn = value as (...args: unknown[]) => unknown

    return ((...args: unknown[]) => brandLeaf(fn(...args), locale)) as T
  }

  if (Array.isArray(value)) {
    return value.map(item => brandLeaf(item, locale)) as T
  }

  if (value !== null && typeof value === 'object') {
    const proto = Object.getPrototypeOf(value)

    if (proto === Object.prototype || proto === null) {
      const out: Record<string, unknown> = {}

      for (const [key, child] of Object.entries(value)) {
        out[key] = brandLeaf(child, locale)
      }

      return out as T
    }
  }

  return value
}

/** Brand every user-visible string (or string-returning formatter) in a catalog/copy tree. */
export function brandDeep<T>(value: T, locale: string): T {
  return brandLeaf(value, locale)
}
