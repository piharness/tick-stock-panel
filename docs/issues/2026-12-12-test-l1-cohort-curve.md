# ISSUE-20261212-01 `test_l1_cohort_curve`：整段重复 + 未定义名 `CC` / `_load`

**状态**：已修（提交 `088f74e3`；③④ 在 `21ced587`）
**发现**：2026-12-12 全量回归（`pytest backend/tests --ignore=backend/tests/backtest`），该文件 6 条恒红，
是剩余 50 条失败里最大的一簇「自伤」。
**影响文件**：`backend/tests/test_l1_cohort_curve.py`

---

## 1 现象

```
test_gate_lets_only_clean_full_sample_decide                 NameError: name 'CC' is not defined
test_gate_never_reports_not_reachable_when_threshold_degenerate  NameError: name 'CC' is not defined
test_published_margin_is_degenerate_on_the_real_numbers      NameError: name 'CC' is not defined
test_contiguous_blocks_splits_at_real_gaps                   NameError: name 'CC' is not defined
test_block_contrast_separates_window_from_caliber            NameError: name 'CC' is not defined
test_artifact_decision_is_not_a_direction_on_partial_data    NameError: name '_load' is not defined
```

6 条全部是 `NameError`，不是断言失败——说明测试根本没跑到被测逻辑。

## 2 根因（三个叠在一起）

1. **整段粘贴两遍**：「判定门 / 窗口结构」那 6 个函数在文件里各出现两次，
   分隔头 `# ---- 判定门` 在第 177 行和第 250 行各一个（两段除空行外逐字节相同）。
2. **别名不一致**：文件顶部 `import _diag_l1_cohort_curve as C`，但这一段写的是 `CC.gate`、
   `CC.contiguous_blocks`……。同名函数**后定义覆盖前定义**，所以真正生效的是第二份（`CC` 那份），
   第一份即使写对了也不会被执行。
3. **`_load()` 从未定义**：两段都调它读产物，但文件里没有这个函数。

一句话：这份测试有 18 个函数名、实际只有 12 个能跑；丢掉的那 6 个恰好是「判定门 / 窗口结构 /
产物自检」——最该有门的部分。

## 3 修复

- 删去第 250 行起的重复段（−73 行），保留第一份；
- `CC.` → `C.`（38 处）；
- 补 `_load()`：读 `analysis/_diag_l1_cohort_curve_result.json`（`C.OUT`），
  并在 docstring 里写明**这是产物自检**——重跑脚本会改读数，改完要按新读数改断言，
  那不是 flaky。

## 4 验收

```
pytest backend/tests/test_l1_cohort_curve.py  →  18 passed（原 12 passed / 6 failed）
```

函数名数量不变（重名覆盖，不增不减），所以条数仍是 18 条。

## 5 相关后续（同一批全量回归里剩下的）

| 编号 | 内容 | 位置 | 状态 |
| --- | --- | --- | --- |
| ③ | 研究脚本改 `etf_watch_portfolio` 的模块级常量不还原，污染后跑的测试 | `analysis/etf_prereg_forward.py:416`、`etf_prereg_20_vs_3x3.py:90` | **已修**（2026-12-12）：`pf.use_slots()` 上下文管理器，退出还原 |
| ④ | 两条时序测试：一条在 timings 落盘前就读它；一条在工作线程里用固定 3s 超时断言 | `test_screener_run_all_progressive` / `test_sector_rotation_derived` | **已修**：前者等 `record_run_timings` 真的落盘（`_wait_run_timings`）；后者改成工作线程置 `entered` 事件、主线程等待，`_wait_until` 默认 3s→5s |

另有一条与本次无关的既有红：`test_matrix_etf_share_fields`（`change_pct` 字段解析，
矩阵改动前后同一条消息）。
