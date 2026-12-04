"""涨停原因 → 题材家族（弱监督归属的唯一实现点）。

为什么需要这一层：`docs/shortline-radar.md` 第十二版把页面主轴换成了「题材战场」，
但战场名来自同花顺概念（`网络安全` 20 只），而当天这批票的涨停原因写的是
「华为昇腾 + 算力」「抗量子密码 + 网络安全」——**概念名与市场语言不是一回事**。

本模块只做一件事：把「涨停原因」这一句人话，变成可归并、可加总的题材标签。

三条纪律（每条都有实验依据，见 `docs/shortline-radar.md` 第十三版）：

1. **只用个股自己的原因，不做传播。** 三种把标签扩散到「没有原因」的票的方法都被
   留出法否掉：概念 Jaccard 最近邻 11.8%、严格同概念（≥2 成员共享窄概念）5.6%、
   概念→题材的朴素贝叶斯 top-3 3.1%。原因是同花顺概念与涨停原因几乎正交
   （首词能在概念表里字面命中的只有 27.2%）。所以本模块**不猜**：没有原因 = 没有题材。
2. **首词优先。** 原因串是「主因+次因」的写法（`民爆+机器人+军工` 讲的是民爆），
   取第一个非噪声词；若该词当天没有同伴，再按顺序找第一个「当天 ≥2 只」的词。
3. **归并靠字面与词表，不靠统计。** 包含关系（`算力` ← `算力租赁`）、三字前后缀
   （`抗量子密码` / `抗量子芯片`）、以及一份**很短**的同义词表（`AI漫剧` / `微短剧`
   → `AI短剧`）。泛词（`AI` `芯片` `华为` `半导体` …）不许当家族名，否则会把
   `存储芯片` / `安全芯片` 合成一个假题材。
"""
from __future__ import annotations

from collections import Counter, defaultdict

#: 不是题材的标签：财报、股东行为、公司行为、交易状态。
#: 判据：把它们当战场名，读者得不到「在炒什么」的任何信息。
STOP_TOKENS: frozenset[str] = frozenset({
    # 财报
    "三季报增长", "三季报扭亏", "三季报减亏", "三季报预增", "三季报大增",
    "半年报增长", "半年报扭亏", "半年报减亏", "半年报预增",
    "一季报增长", "一季报扭亏", "一季报减亏", "一季报预增",
    "年报增长", "年报扭亏", "年报减亏", "年报预增",
    "中报增长", "中报扭亏", "中报减亏", "中报预增",
    "业绩增长", "业绩预增", "业绩扭亏", "业绩减亏", "业绩大幅增长",
    "预盈预增", "扭亏为盈", "减亏", "净利润增长", "营收增长",
    # 股东 / 公司行为
    "回购", "股份回购", "回购提议", "回购注销", "回购完毕", "回购完成", "回购增持",
    "增持", "股东增持", "高管增持", "控股股东增持", "拟增持",
    "股权激励", "股权转让", "协议转让", "控制权拟变更", "控制权变更",
    "资产重组", "重大资产重组", "并购重组", "重组", "资产收购", "资产出售",
    "定增", "定增扩产", "定增受理", "定增获批", "定增预案",
    "复牌", "停牌", "摘帽", "撤销风险警示", "申请摘帽", "ST板块", "次新股",
    "国企改革", "央企改革", "国资入股",
    # 交易/描述性短语
    "海外业务", "海外业务放量", "此前涨幅较大", "超跌反弹", "机构调研",
    "中标", "订单", "产能扩张", "新品研发", "产品涨价", "提价",
})

#: 泛词：可以出现在原因里，但不许当家族名（否则 `存储芯片`/`安全芯片` 会被吞并）。
GENERIC_PARENTS: frozenset[str] = frozenset({
    "AI", "芯片", "华为", "科技", "软件", "数据", "通信", "电子", "汽车",
    "医药", "化工", "有色", "机械", "电力", "消费", "金融", "军工", "国企",
    "央企", "半导体", "新能源", "经济", "产业", "行业", "概念", "板块",
})

#: 允许「包含归并」的词根：两字伞形词，且必须是真正的题材名。
#: 不加白名单会出现 `智能`（智能机器人/智能算力）、`高端` 这类桥接词，
#: 把机器人和算力并成一个巨大组件（实测：12-03 全部题材被并成「人形机器人」）。
THEME_ROOTS: frozenset[str] = frozenset({
    "算力", "光伏", "风电", "核电", "水电", "储能", "氢能", "锂电", "稀土",
    "黄金", "白酒", "液冷", "军工", "航运", "港口", "券商", "种业", "养殖",
    "机器人", "PCB", "CPO", "光模块", "固态电池", "商业航天", "卫星",
    "创新药", "医疗器械", "电网", "特高压", "煤炭", "钢铁", "游戏", "影视",
    "出版", "教育", "旅游", "零售", "食品", "家电", "家居", "造纸", "包装",
    "物流", "航空", "环保", "水务", "燃气", "石油", "天然气", "农业",
})

#: 同义词：字面归并抓不到的等价说法。**故意很短** —— 每加一条都要有当日语料依据，
#: 否则它会变成第二套口径。
SYNONYMS: dict[str, str] = {
    "AI漫剧": "AI短剧", "漫剧": "AI短剧", "微短剧": "AI短剧", "短剧": "AI短剧",
    "共封装光学": "CPO", "共封装光学(CPO)": "CPO",
    "抗量子芯片": "抗量子密码",
}


def parse_reason(raw: str | None) -> list[str]:
    """`"A+B+C"` → `["A","B","C"]`。去空、去重、保序。"""
    parts = [p.strip() for p in str(raw or "").split("+")]
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def normalize_token(token: str) -> str:
    """去「概念/板块」后缀、套同义词。引号保留：`“羊”字辈` 的引号是名字的一部分。"""
    t = token.strip()
    t = SYNONYMS.get(t, t)
    for suffix in ("概念", "板块"):
        if t.endswith(suffix) and len(t) > len(suffix) + 1:
            t = t[: -len(suffix)]
    return t


def is_stop(token: str) -> bool:
    if token in STOP_TOKENS:
        return True
    # 地方国资：福建国资 / 上海国资 / 深圳国资 … 都是股权属性，不是题材
    return bool(token.endswith("国资") and len(token) <= 6)


#: 子串匹配的**已知误判**：中文没有分词器时，短词根会嵌在无关词里。
#: `国家电网预中标` 含「家电」、`光伏建筑一体化` 里的「建筑」不是词根但要小心同类。
#: 这里把真实语料里扫到的钉住（2026-12-04，60 天语料共 13 个冲突 token）：
#: 匹配前先把左列替换成右列，既排除误判，又保住真正该命中的词根。
SUBSTRING_FALSE_POSITIVES: dict[str, str] = {
    "国家电网": "电网",
}


def _unmask(token: str) -> str:
    """把已知误判子串替换成正确词根，再交给子串匹配。"""
    for wrong, right in SUBSTRING_FALSE_POSITIVES.items():
        if wrong in token:
            token = token.replace(wrong, right)
    return token


# ======================================================================
# 家族归并
# ======================================================================
def build_family_map(token_counts: Counter[str] | dict[str, int]) -> dict[str, str]:
    """token → 家族名。输入是**语料窗口内的词频**（任意位置，不是当日首词频）。

    规则只有一条：**家族 = 词里包含的最长伞形词根**（`THEME_ROOTS`）；
    不含词根时，家族 = 它自己。词根之间不合并 —— 否则 `AI算力PCB` 这种
    「两个词根都沾」的复合词会把算力和 PCB 并成同一个题材。

    为什么不做通用前后缀合并：`拟收购*` / `半导体*` / `*零部件` 这些通用词
    会把全市场串成一个组件（实测：12-03 的 8 条题材被并成「人形机器人」一条）。
    该合并的等价说法（`AI漫剧`→`AI短剧`）放 `SYNONYMS`，一条一行，可审。

    **排序必须完全确定**：`THEME_ROOTS` 有 40 个 2 字词根，`sorted(key=len)` 对
    同长度的相对顺序取决于 frozenset 的迭代顺序（受 PYTHONHASHSEED 影响），而
    `光伏储能` / `航空军工` 这类 token 会同时匹配两个同长度词根 —— 实测同一份
    数据三次跑出 908/919/912 个周期。所以同长度再按字典序排，跨进程一致。
    """
    roots = sorted(THEME_ROOTS, key=lambda r: (-len(r), r))  # 最长优先，同长按字面
    out: dict[str, str] = {}
    for token, count in token_counts.items():
        if not token or count < 1 or is_stop(token) or token in GENERIC_PARENTS:
            continue
        probe = _unmask(token)
        for root in roots:
            if root in probe:
                out[token] = root
                break
        else:
            out[token] = token
    return out


def pick_theme(
    tokens: list[str], family_counts: dict[str, int], families: dict[str, str],
    *, min_peers: int = 2,
) -> tuple[str | None, str | None]:
    """从一句原因里选题材：返回 (家族名, 命中的原词)。

    先按顺序找第一个「当天 ≥min_peers 只」的词；都没有就取第一个非噪声词
    （它会是孤证，但至少保留了市场原话）。
    """
    normalized = [normalize_token(t) for t in tokens]
    normalized = [t for t in normalized if t and not is_stop(t)]
    if not normalized:
        return None, None
    for token in normalized:
        fam = families.get(token, token)
        if family_counts.get(fam, 0) >= min_peers:
            return fam, token
    token = normalized[0]
    return families.get(token, token), token


def theme_counts(
    day_reasons: dict[str, list[str]], families: dict[str, str],
) -> tuple[Counter[str], dict[str, str]]:
    """当日每只票的首选词族 → (family_counts, symbol→token)。"""
    first_tokens: dict[str, str] = {}
    for symbol, tokens in day_reasons.items():
        normalized = [normalize_token(t) for t in tokens]
        normalized = [t for t in normalized if t and not is_stop(t)]
        if normalized:
            first_tokens[symbol] = normalized[0]
    counts: Counter[str] = Counter()
    for token in first_tokens.values():
        counts[families.get(token, token)] += 1
    return counts, first_tokens


# ======================================================================
# 题材合并（共提及）
# ======================================================================
def merge_themes(
    stock_families: dict[str, set[str]], family_counts: dict[str, int],
) -> tuple[dict[str, str], dict[tuple[str, str], int]]:
    """把「同一批票会一起说」的家族并成一个题材，返回 (family→canonical, 边权)。

    只看**已成型**的家族（当日 ≥2 只）：一只票的原因里同时出现 A 和 B，就是 A、B
    之间的一条边（弱监督：股票自己说的，不是我们猜的）。

    合并门槛 `max(3, 0.6 × min(两族只数))`：既要求「至少 3 只票同时提到」，
    也要求「小家族里至少六成的票认可」。不设这个门槛会顺着 `算力—光模块—机器人`
    的边把所有题材串成一个组件（实测 12-02：17 只被并成一条，机器人也被卷进去）。

    合并后 canonical = 族内**首词成员最多**的那个（并列取更长、更具体）。
    """
    edges: Counter[tuple[str, str]] = Counter()
    for fams in stock_families.values():
        items = sorted(fams)
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                edges[(items[i], items[j])] += 1

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (a, b), n in edges.items():
        need = max(3.0, 0.6 * min(family_counts.get(a, 0), family_counts.get(b, 0)))
        if n < need:
            continue
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    groups: dict[str, list[str]] = defaultdict(list)
    for fam in family_counts:
        if family_counts[fam] > 0:
            groups[find(fam)].append(fam)
    canonical: dict[str, str] = {}
    for fams in groups.values():
        best = max(fams, key=lambda f: (family_counts[f], len(f)))
        for fam in fams:
            canonical[fam] = best
    # 只出现一次、未进图的家族也映射到自己
    for fam in family_counts:
        canonical.setdefault(fam, fam)
    return canonical, dict(edges)
