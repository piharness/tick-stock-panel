import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { ECharts } from 'echarts'
import { useChartTheme } from '@/lib/theme'
import type { EtfIntradayByTime, EtfIndustryTimingRow } from '@/lib/api'

// 序列色走语义而非涨跌红绿：整体曲线用 accent（蓝，可交互/达标），行业覆盖用 amber（注意）。
// 买/卖点是「参考点」不是价格涨跌，同样不用 bull/bear。
const POOLED_COLOR = '#3B82F6'
const IND_COLOR = '#F59E0B'

interface Props {
  pooled: EtfIntradayByTime[]
  industry: EtfIndustryTimingRow | null
  buy: { hm: string; bp: number }
  sell: { hm: string; bp: number }
  height?: number
}

/**
 * 「各时点成交价相对当日收盘的偏离」交互曲线。
 * 整体 48 时点均线 + 可选行业覆盖线，标注历史最佳买/卖点（0 线 = 当日收盘）。
 */
export function TimingDeviationChart({ pooled, industry, buy, sell, height = 280 }: Props) {
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const roRef = useRef<ResizeObserver | null>(null)
  const ct = useChartTheme()

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    let chart = chartRef.current
    if (!chart) {
      chart = echarts.init(el)
      chartRef.current = chart
      roRef.current = new ResizeObserver(() => chart!.resize())
      roRef.current.observe(el)
    }

    const hms = pooled.map(p => p.hm)
    const indMap = new Map((industry?.curve ?? []).map(p => [p.hm, p.mean]))
    const indData = hms.map(h => indMap.get(h) ?? null)

    const option: echarts.EChartsOption = {
      animation: false,
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        borderWidth: 1,
        padding: [6, 10],
        textStyle: { color: ct.tooltipText, fontSize: 11, fontFamily: 'JetBrains Mono, monospace' },
        formatter: (params: any) => {
          const arr = Array.isArray(params) ? params : [params]
          const t = arr[0]?.axisValue ?? ''
          const lines = arr
            .filter((p: any) => p.value != null)
            .map((p: any) => `${p.marker}${p.seriesName} ${p.value > 0 ? '+' : ''}${p.value}bp`)
          return `<div style="font-family:JetBrains Mono,monospace">${t}<br/>${lines.join('<br/>')}</div>`
        },
      },
      grid: { left: 52, right: 16, top: 30, bottom: 30 },
      xAxis: {
        type: 'category',
        data: hms,
        boundaryGap: false,
        axisLine: { lineStyle: { color: ct.border } },
        axisTick: { show: false },
        axisLabel: {
          color: ct.text, fontSize: 10, fontFamily: 'JetBrains Mono, monospace', interval: 7,
        },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        name: 'bp',
        nameTextStyle: { color: ct.text, fontSize: 9 },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: ct.text, fontSize: 10, fontFamily: 'JetBrains Mono, monospace',
          formatter: (v: number) => `${v > 0 ? '+' : ''}${v}`,
        },
        splitLine: { lineStyle: { color: ct.grid } },
      },
      series: [
        {
          name: '整体',
          type: 'line',
          data: pooled.map(p => p.mean),
          symbol: 'none',
          lineStyle: { width: 2, color: POOLED_COLOR },
          markLine: {
            silent: true,
            symbol: 'none',
            lineStyle: { color: ct.border, type: 'dashed', width: 1 },
            label: { show: false },
            data: [{ yAxis: 0 }],
          },
          markPoint: {
            symbolSize: 42,
            label: { show: true, color: '#fff', fontSize: 10, fontFamily: 'JetBrains Mono, monospace', formatter: (p: any) => p.name },
            data: [
              { name: '买', coord: [buy.hm, buy.bp], itemStyle: { color: POOLED_COLOR } },
              { name: '卖', coord: [sell.hm, sell.bp], itemStyle: { color: IND_COLOR } },
            ],
          },
        },
        ...(industry
          ? [{
              name: industry.industry,
              type: 'line' as const,
              data: indData,
              symbol: 'none',
              connectNulls: true,
              lineStyle: { width: 1.6, color: IND_COLOR, type: 'dashed' as const },
            }]
          : []),
      ],
    }
    chart.setOption(option, true)
  }, [pooled, industry, buy, sell, ct])

  useEffect(() => () => {
    roRef.current?.disconnect()
    chartRef.current?.dispose()
    chartRef.current = null
    roRef.current = null
  }, [])

  return <div ref={containerRef} style={{ height }} className="w-full" />
}
