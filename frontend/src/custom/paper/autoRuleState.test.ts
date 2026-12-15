// @vitest-environment jsdom
/** 自动跟单启用状态：与对比页 auto_rules 徽标一致走 accent，不用 bear 价格色。 */
import { describe, expect, it } from 'vitest'
import { autoRuleDotClass, autoRuleToggleClass } from './Page'

describe('自动跟单启用状态色', () => {
  it('启用圆点与按钮都走 accent，不使用 bear', () => {
    expect(autoRuleDotClass(true)).toBe('bg-accent')
    expect(autoRuleDotClass(true)).not.toContain('bear')
    expect(autoRuleToggleClass(true)).toContain('text-accent')
    expect(autoRuleToggleClass(true)).toContain('bg-accent/10')
    expect(autoRuleToggleClass(true)).not.toContain('bear')
  })

  it('停用状态保持 muted/elevated', () => {
    expect(autoRuleDotClass(false)).toBe('bg-muted')
    expect(autoRuleToggleClass(false)).toBe('bg-elevated text-muted hover:text-secondary')
  })
})
