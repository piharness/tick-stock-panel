"""涨停原因 → 题材家族：口径的唯一定义点。

这些测试守的不是「分得好看」，而是三条能被证伪的性质：
  1. 噪声词不进题材（财报/回购/国资/定增…）；
  2. 词根归并只认伞形词，泛词（芯片/华为/AI）不许吞并具体题材；
  3. 共提及合并不会顺着一条边把全市场串成一个组件。
"""
from __future__ import annotations

from collections import Counter

from app.services import reason_themes as rt


# ----------------------------------------------------------------------
# 解析与规范化
# ----------------------------------------------------------------------
def test_parse_reason_splits_and_dedupes():
    assert rt.parse_reason("华为昇腾+算力+ 华为昇腾 + ") == ["华为昇腾", "算力"]
    assert rt.parse_reason(None) == []
    assert rt.parse_reason("") == []


def test_normalize_strips_suffix_and_applies_synonyms():
    assert rt.normalize_token("算力租赁概念") == "算力租赁"
    assert rt.normalize_token("人形机器人板块") == "人形机器人"
    assert rt.normalize_token("AI漫剧") == "AI短剧"
    assert rt.normalize_token("微短剧") == "AI短剧"
    # 引号是玄学题材名字的一部分，不能剥
    assert rt.normalize_token("“羊”字辈") == "“羊”字辈"


def test_stop_tokens_are_not_themes():
    for word in ("三季报增长", "股份回购", "股权激励", "定增", "摘帽"):
        assert rt.is_stop(word)
    for word in ("福建国资", "上海国资"):
        assert rt.is_stop(word)
    # 具体重组（兵装重组）是题材，泛「资产重组」不是
    assert not rt.is_stop("兵装重组")
    assert rt.is_stop("重大资产重组")
    assert not rt.is_stop("华为昇腾")


# ----------------------------------------------------------------------
# 家族归并
# ----------------------------------------------------------------------
def test_family_map_uses_longest_root():
    counts = Counter({"算力": 9, "算力租赁": 6, "算力服务": 3, "PCB": 5, "AI算力PCB": 2})
    fam = rt.build_family_map(counts)
    assert fam["算力租赁"] == "算力"
    assert fam["算力服务"] == "算力"
    # AI算力PCB 同时含「算力」「PCB」，取最长词根 → PCB
    assert fam["AI算力PCB"] == "PCB"


def test_family_map_does_not_swallow_specific_themes():
    counts = Counter({"芯片": 9, "存储芯片": 5, "安全芯片": 4, "华为": 8, "华为昇腾": 6})
    fam = rt.build_family_map(counts)
    # 泛词不当词根：存储芯片/安全芯片各自成族
    assert fam["存储芯片"] == "存储芯片"
    assert fam["安全芯片"] == "安全芯片"
    assert fam["华为昇腾"] == "华为昇腾"


def test_family_map_never_bridges_two_roots():
    counts = Counter({"算力": 9, "PCB": 8, "AI算力PCB": 4, "PCB刀具": 3})
    fam = rt.build_family_map(counts)
    assert fam["算力"] == "算力"
    assert fam["PCB"] == "PCB"
    assert fam["AI算力PCB"] == "PCB"
    assert fam["PCB刀具"] == "PCB"


# ----------------------------------------------------------------------
# 选题材词
# ----------------------------------------------------------------------
def test_pick_theme_prefers_first_supported_token():
    families = {"算力": "算力", "词元工厂": "词元工厂", "华为昇腾": "华为昇腾"}
    counts = {"算力": 5, "华为昇腾": 4, "词元工厂": 1}
    # 首词「词元工厂」当天只有 1 只 → 退到第一个有同伴的词
    assert rt.pick_theme(["词元工厂", "算力", "华为昇腾"], counts, families) == ("算力", "算力")


def test_pick_theme_keeps_first_token_when_nothing_supported():
    families = {"显示面板": "显示面板"}
    assert rt.pick_theme(["显示面板", "国企改革"], {}, families) == ("显示面板", "显示面板")


def test_pick_theme_returns_none_for_all_stopwords():
    assert rt.pick_theme(["三季报增长", "股份回购"], {}, {}) == (None, None)


def test_theme_counts_ignores_stopwords():
    day = {"A": ["三季报增长", "算力"], "B": ["算力租赁"], "C": ["回购"]}
    families = {"算力": "算力", "算力租赁": "算力"}
    counts, first = rt.theme_counts(day, families)
    assert counts["算力"] == 2
    assert "C" not in first


# ----------------------------------------------------------------------
# 共提及合并
# ----------------------------------------------------------------------
def test_merge_requires_strong_edge():
    counts = {"A": 7, "B": 6, "C": 2}
    stock_families = {
        **{f"s{i}": {"A", "B"} for i in range(5)},
        "x1": {"B", "C"},
        "x2": {"B", "C"},
        **{f"a{i}": {"A"} for i in range(2)},
        **{f"c{i}": {"C"} for i in range(2)},
    }
    canonical, edges = rt.merge_themes(stock_families, counts)
    assert canonical["A"] == canonical["B"]
    # C 只有 2 只，B-C 边权 2 < max(3, 0.6*2) → 不并入
    assert canonical["C"] == "C"
    assert edges[("A", "B")] == 5


def test_merge_does_not_chain_small_themes():
    """12-02 的真实教训：光模块 2 只、华为昇腾 7 只，若允许弱边成链，
    会把机器人也卷进算力组件。"""
    counts = {"华为昇腾": 7, "算力": 6, "光模块": 2, "机器人": 2}
    stock_families = {
        **{f"h{i}": {"华为昇腾", "算力"} for i in range(4)},
        **{f"s{i}": {"算力", "光模块"} for i in range(3)},
        "r1": {"华为昇腾", "机器人"},
        "r2": {"华为昇腾", "机器人"},
    }
    canonical, _ = rt.merge_themes(stock_families, counts)
    assert canonical["算力"] == canonical["华为昇腾"]
    assert canonical["光模块"] == canonical["华为昇腾"]
    assert canonical["机器人"] == "机器人"


def test_merge_names_by_largest_member():
    counts = {"华为昇腾": 3, "算力": 6}
    stock_families = {f"s{i}": {"华为昇腾", "算力"} for i in range(3)}
    canonical, _ = rt.merge_themes(stock_families, counts)
    # 首词成员更多的是「算力」，合并后名字取它
    assert canonical["华为昇腾"] == "算力"


# ----------------------------------------------------------------------
# 确定性：同一份语料，跨进程必须给出同一张映射
# ----------------------------------------------------------------------
def test_family_map_is_deterministic_across_hash_seeds():
    """`THEME_ROOTS` 有 40 个 2 字词根，同长度词根的顺序曾经取决于 set 哈希。

    后果不是「分得不好看」，而是**同一份数据三次跑出 908/919/912 个题材周期**。
    进程内跑两次抓不到这个问题（hash 只在进程启动时随机一次），必须起子进程。
    """
    import os
    import subprocess
    import sys

    code = (
        "import json;from collections import Counter;"
        "from app.services import reason_themes as rt;"
        "c=Counter({t:3 for t in ['光伏储能','航空军工','港口物流','家居零售','CPO光模块','国家电网预中标']});"
        "print(json.dumps(rt.build_family_map(c),ensure_ascii=False,sort_keys=True))"
    )
    outputs = set()
    for seed in ("0", "1", "2", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": "."}
        proc = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        outputs.add(proc.stdout.strip())
    assert len(outputs) == 1, f"跨进程不相同：{outputs}"


def test_same_length_roots_do_not_depend_on_set_order():
    """同长度词根按字典序（Unicode 码位），不按 set 迭代顺序。

    断言的是**可预测**，不是「语义更对」：`航空军工` 归「军工」是因为
    '军'(U+519B) < '航'(U+822A)，不是因为军工更贴切。这类复合词本来就该由
    SYNONYMS 或人工裁决，规则只负责不让它随进程漂移。
    """
    fam = rt.build_family_map(Counter({"光伏储能": 2, "航空军工": 2}))
    assert fam["光伏储能"] == "储能"   # '储'(U+50A8) < '光'(U+5149)
    assert fam["航空军工"] == "军工"   # '军'(U+519B) < '航'(U+822A)
    # 再跑一次必须一样
    assert rt.build_family_map(Counter({"光伏储能": 2})) == {"光伏储能": "储能"}


def test_substring_false_positive_is_masked():
    """`国家电网预中标` 字面含「家电」，但它是电网 —— 子串匹配的固有误判。"""
    fam = rt.build_family_map(Counter({"国家电网预中标": 3}))
    assert fam["国家电网预中标"] == "电网"
