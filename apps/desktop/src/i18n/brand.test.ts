import { describe, expect, it } from 'vitest'

import { brandDeep, brandInline, brandMarketName, brandName, brandText } from './brand'

describe('redesign product branding', () => {
  it('uses the custom product and market names per locale', () => {
    expect(brandName('en')).toBe('DechnicAuditor')
    expect(brandName('zh-CN')).toBe('智能审')
    expect(brandMarketName('en')).toBe('DechnicAuditor Market')
    expect(brandMarketName('zh-TW')).toBe('智能审市场')
  })

  it('rewrites product-name copy but leaves CLI paths and identifiers alone', () => {
    expect(brandText('Hermes Market', 'en')).toBe('DechnicAuditor Market')
    expect(brandText('Welcome to Hermes Agent', 'en')).toBe('Welcome to DechnicAuditor')
    expect(brandText('欢迎使用 Hermes', 'zh')).toBe('欢迎使用智能审')
    expect(brandText('Hermes Market', 'zh')).toBe('智能审市场')
    expect(brandText('Run `hermes model` with HERMES_HOME set', 'en')).toBe(
      'Run `hermes model` with HERMES_HOME set'
    )
  })

  it('brands hardcoded runtime messages inline without eating the surrounding spaces', () => {
    expect(brandInline('Signed out of Hermes. Hermes Desktop is ready.', 'en')).toBe(
      'Signed out of DechnicAuditor. DechnicAuditor Desktop is ready.'
    )
    expect(brandInline('Signed out of Hermes. Hermes Desktop is ready.', 'zh')).toBe(
      'Signed out of 智能审. 智能审桌面版 is ready.'
    )
  })

  it('brands nested copy trees and their formatter functions', () => {
    const copy = {
      title: 'Welcome to Hermes',
      items: (count: number) => `${count} Hermes items`,
      nested: { market: 'Hermes Market' }
    }
    const branded = brandDeep(copy, 'en')

    expect(branded.title).toBe('Welcome to DechnicAuditor')
    expect(branded.items(3)).toBe('3 DechnicAuditor items')
    expect(branded.nested.market).toBe('DechnicAuditor Market')
  })
})
