// @vitest-environment jsdom
/**
 * 套路裁决 —— 断言「裁决不是推荐」的口径不被改坏。
 *
 * 这个页面最容易被改坏的不是样式，是「口径」：
 *   1. 三个套路各自的 verdict 必须在卡上（无预测力 / 有 edge 但散户吃不到 / 胜率≈抛硬币）；
 *   2. 每个数字都要有样本或口径（r 值、n、毛读数）；
 *   3. 边界必须比结论更醒目（信息时间差、数据盲区）；
 *   4. 三把锁（负和 / 反身性 / 容量）必须都在，不能只留一张卡。
 *
 * 这些断言只看 DOM，不看样式。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it } from 'vitest'

import { Playbook } from './Page'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

async function render() {
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/playbook']}>
        <Playbook />
      </MemoryRouter>,
    )
  })
  return host
}

it('三个套路各带一个裁决判定', async () => {
  const el = await render()
  for (const v of ['无预测力', '有 edge，但散户吃不到', '胜率 ≈ 抛硬币']) {
    expect(el.textContent).toContain(v)
  }
})

it('情绪温度计四个量的 r 值都在，且标注无预测力', async () => {
  const el = await render()
  expect(el.textContent).toContain('情绪温度计')
  expect(el.textContent).toContain('封板率')
  expect(el.textContent).toContain('1进2晋级率')
  expect(el.textContent).toContain('昨日涨停溢价')
  expect(el.textContent).toContain('最高板')
  expect(el.textContent).toContain('后视镜')
})

it('量化席位卡带样本数与信息时间差边界', async () => {
  const el = await render()
  expect(el.textContent).toContain('量化首板平铺')
  expect(el.textContent).toContain('n = 2522')
  expect(el.textContent).toContain('龙虎榜是 T+1 盘后才披露')
})

it('北交所卡必须点明数据盲区', async () => {
  const el = await render()
  expect(el.textContent).toContain('北交所 30cm 首板')
  expect(el.textContent).toContain('胜率只有 49.7%')
  expect(el.textContent).toContain('涨停池 254 个交易日里北交所样本是 0')
})

it('三把锁（负和 / 反身性 / 容量）必须都在', async () => {
  const el = await render()
  for (const w of ['负和', '反身性', '容量']) {
    expect(el.textContent).toContain(w)
  }
})

it('收束句必须落在「不是燃料」而非推荐某个套路', async () => {
  const el = await render()
  expect(el.textContent).toContain('它不是燃料')
})
