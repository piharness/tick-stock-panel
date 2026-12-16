/**
 * 设计系统出口 —— 页面只从这里 import, 不直接依赖内部文件。
 *
 * 目的: 以后换实现 (例如把 Badge 换成 Radix) 时, 改动只发生在这个目录里。
 * 契约见 docs/ui-design-language.md。
 */
export { PageFrame } from './PageFrame'
export { Tabs, type TabItem } from './Tabs'
export { Panel, SectionHeading } from './Panel'
export { Stat, StatStrip, InlineStat, type StatTone } from './Stats'
export { Badge, CatBadge, Dot, Callout, Label, SubHeading, type Tone, type CatTone } from './primitives'
export {
  Card, Metric, MetricGrid, Table, TableRow, TableHeaderCell, TableCell, Footnote, SignedNumber,
} from './Content'
export { Button, IconButton, Segmented, SearchField, Toolbar } from './Controls'
export { Prose, ReaderLayout, RailBlock } from './Prose'
