import type { Config } from 'tailwindcss'
import animate from 'tailwindcss-animate'

// 设计语言 §6.0:暗色为主 + 电光蓝强调 + 等宽数字
export default {
  darkMode: ['class'],
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    container: { center: true, padding: '1rem' },
    extend: {
      colors: {
        // §6.0.1 色板 — CSS variables 见 src/index.css
        // 注意: base 与字号 token 撞名, text-base 会生成 color 规则 (文字变背景色)。
        // 语义字号统一用下面的 label/meta/body/title/heading/hero，禁用 text-base。
        base:      'hsl(var(--base) / <alpha-value>)',
        surface:   'hsl(var(--surface) / <alpha-value>)',
        elevated:  'hsl(var(--elevated) / <alpha-value>)',
        border:    'hsl(var(--border) / <alpha-value>)',
        foreground: 'hsl(var(--fg-primary) / <alpha-value>)',
        secondary:  'hsl(var(--fg-secondary) / <alpha-value>)',
        muted:      'hsl(var(--fg-muted) / <alpha-value>)',
        accent:     'hsl(var(--accent) / <alpha-value>)',
        // A 股语义色:仅用于价格 / K 线,不用于 UI 状态
        bull:       'hsl(var(--bull) / <alpha-value>)',
        bear:       'hsl(var(--bear) / <alpha-value>)',
        warning:    'hsl(var(--warning) / <alpha-value>)',
        danger:     'hsl(var(--danger) / <alpha-value>)',
        // 分类色:只在「类别互斥」时用 (主场 / 标签 / 口径组), 不当装饰色
        cat1:       'hsl(var(--cat-1) / <alpha-value>)',
        cat2:       'hsl(var(--cat-2) / <alpha-value>)',
        cat3:       'hsl(var(--cat-3) / <alpha-value>)',
        cat4:       'hsl(var(--cat-4) / <alpha-value>)',
        cat5:       'hsl(var(--cat-5) / <alpha-value>)',
        cat6:       'hsl(var(--cat-6) / <alpha-value>)',
      },
      fontFamily: {
        sans: ['Inter', '"HarmonyOS Sans SC"', '"PingFang SC"', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', '"IBM Plex Mono"', 'ui-monospace', 'monospace'],
      },
      // 语义字阶（设计语言 §2.3 的唯一实现）：页面禁止再写 text-[10px]/text-[11px] 等临时字号。
      // label 10 / meta 11 / body 13 / title 14 / heading 18 / hero 22。
      fontSize: {
        label: ['10px', { lineHeight: '16px' }],
        meta: ['11px', { lineHeight: '16px' }],
        body: ['13px', { lineHeight: '20px' }],
        title: ['14px', { lineHeight: '20px', letterSpacing: '-0.01em' }],
        heading: ['18px', { lineHeight: '24px', letterSpacing: '-0.01em' }],
        hero: ['22px', { lineHeight: '28px', letterSpacing: '-0.02em' }],
      },
      borderRadius: {
        card: '8px',
        btn: '6px',
        input: '4px',
        chip: '4px',
        dialog: '12px',
      },
      transitionTimingFunction: {
        // §6.0.4 Linear/Vercel 同款缓动
        smooth: 'cubic-bezier(0.16, 1, 0.3, 1)',
      },
    },
  },
  plugins: [animate],
} satisfies Config
