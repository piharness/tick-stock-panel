# WorkBuddy → DeepSeek Harness 交接报告（2026-12-15）

> 范围：`D:\DSH\tick-stock-panel` 及本机 DSH 全局配置。
> 结论：WorkBuddy 一个月的**内容产物（git 历史 + `analysis/` + `docs/` + 代码）全部保留**；
> 工作流、全局规则、记忆与自动化已交接给 DSH；仓库内 workbuddy 临时残留已清理或归档。
> 原始记忆 / 旧技能 / automation / junit 归档在 `D:\DSH\_archive\workbuddy-2026-12-15\`（12.5 MB，不进 git）。

## 1. 现状盘点（迁移前）

### 1.1 Git 与协作面

| 项 | 迁移前状态 |
|---|---|
| 分支 | `main`，与 `origin/main` 同步（`6496d7cc`） |
| 提交总数 | 1978；2026-11-03 17:47 基线 `d192a1f7` 之后 **711 个**（`chore(autosync)` 92 个） |
| 工作区 | 干净；`.git/hooks` 已装 pre-commit / post-commit |
| 快照 | `refs/wb/checkpoints` 340 条（迁移后 → `refs/autosync/checkpoints`） |
| 旧 worktree | 4 个残留：仓库内 `.worktrees/head-check`、`.worktrees/slate-head`，仓库外 `D:\DSH\_baseline_wt`（另有 `D:\DSH\tick-stock-panel` 本身）；3 个旧检出提交均已被 main 覆盖或重复（`head-check` 的 08bcd2bf 与 main 上 cf03d02b 补丁逐字节相同） |
| autosync | Stop/FinalStop → `~/.wb-switch/hook.sh` → `scripts/git_autosync.py --hook`；状态在 `.workbuddy/git/` |

### 1.2 内容产物（保留，未删）

一个月（基线 → 2026-12-15）共改动 **2373 个文件、+678,910 / −2,921 行**：

| 目录 | 新增 | 已跟踪总数 | 说明 |
|---|---|---|---|
| `analysis/` | 1070 | 1070 | 研究脚本与证据；`_diag*` 733、`_scratch*` 34、`_probe*` 32、`_verify*` 17、`_k3*` 6、ETF 相关 7 等 |
| `docs/` | 224 | 259 | 研究/裁决/方案文档（含 `structural-edge/`、`method-dossiers/` 等子目录） |
| `backend/` | 316 | 1078 | 后端实现与测试 |
| `frontend/` | 457 | 848 | 前端页面与组件 |
| `scripts/` | 61 | 64 | 研究/运维/自动同步脚本 |
| `reports/` | 2 | 3 | 报告（另有 4 个 ignored 报告产物保留） |
| `data/` | 12 | 12 | 跟踪的证据 JSON 等；另有 727 个 ignored 运行时数据保留 |
| `.tmp/` | 20 | 20 | 已跟踪的一次性脚本/数据，**保留**（不是临时垃圾） |
| `gui-test-screenshots/` | 10 | 34 | 截图 |

本次没有改业务代码、依赖或数据；研究结论与可复现脚本仍在原位置。

### 1.3 WorkBuddy 遗留与清理结果

| 路径 | 迁移前体积 | 处理 |
|---|---|---|
| `.workbuddy/` | 344.3 MB（`tmp/` 319.9：6 个 Chrome 用户配置、tdxprobe、探针 jsonl；`_handbook_audit/` 9.9；`pytest_tmp/` 6.8；`shots/` 3.4；`memory/` 2.1） | 记忆/automation/v13b/旧技能/钩子先归档，其余删除 |
| `.workbuddy-ai/` | ~0 MB（3 个旧记忆文件） | 归档后删除 |
| `.worktrees/` + `D:\DSH\_baseline_wt` | 71.1 + 54.4 MB | `git worktree remove --force`，已 prune；`git worktree list` 只剩主检出 |
| `.chrome-cdp` ~ `.chrome-cdp5` | 约 64.6 MB | 删除/移入归档 trash（`.chrome-cdp5` 留在归档 trash，可后删） |
| 根目录 `.junit*.xml` | 118 个，0.8 MB | 删除（2026-11-30 的归档副本在 `_archive/.../junit-archive-20261130/`） |
| 根目录 `.pytest_tmp/` | 460.5 MB（619 项） | 删除；当前仅保留本次验证的 `junit_migration.xml` |
| `backend/.pytest_tmp/`（22 个旧 junit）、`backend/.pytest_cache`、`backend/.ruff_cache`、根 `.pytest_cache`、`.ruff_cache` | — | 删除 |
| 根 `.perf_baseline.json`、`.perf_lazy.json` | — | 删除 |
| `.env` | 与 `.env.example` 逐字节相同（无密钥） | 保留；`.env` 仍在 `.gitignore` |
| `.tmp/` | 3.2 MB，20 个**已跟踪**文件 | 保留（曾被清理误删，已 `git restore -- .tmp` 恢复） |
| `data/` | 727 个 ignored 条目 | 全部保留 |

清理后仓库根目录只剩跟踪文件 + `.env`、`.dsh/`（忽略的 autosync 状态）、`.pytest_tmp/junit_migration.xml`。
根目录 `.workbuddy`、`.workbuddy-ai`、`.worktrees`、`.chrome-cdp*`、`.junit*` 均已不存在。

### 1.4 用户级 WorkBuddy 数据（未删除）

- `~/.workbuddy/` **7.5 GB**（其中本仓会话 `projects/d-DSH-tick-stock-panel` 1.0 GB）；`~/.wb-switch/` 2.8 MB（账号/用量/hook 日志）。
  这些不在仓库内，本次保留；不再使用 WorkBuddy 后可整目录归档或卸载时一并清理。
- WorkBuddy 应用当前仍在运行（会继续更新 `~/.workbuddy/memory`、日志）。

## 2. 全部默认 / 全局规则清单

### 2.1 DSH 本机全局

| 位置 | 规则内容 |
|---|---|
| `~/.dsh/AGENTS.md` | 本机固定指令层（本轮更新）：Windows/GBK；工作区 `D:\DSH\*`、DSH 部署在 `D:\Explore\DSH`；PATH 上 WorkBuddy PortableGit/Python 的坑；浏览器规则（ego-browser，禁原生 Chrome headless）；DSH hooks/技能/默认模式入口；先读后改/最小改动/不做破坏性 git/不写密钥；权限 `workspace-write + ask`（2026-12-15 校正）；Windows ACL 只有 partial 强制力 |
| `~/.dsh/profiles/web/cordis.patch.yml` | 默认模型 `deepseek-official/deepseek-flash` + `reasoningEffort: high`；`sandbox-policy: workspace-write`；`permission.defaultPreset: workspace-write`（**本轮由 `danger-full-access` 改回**，预设含 read-only / workspace-write / danger-full-access，approval 为 ask/ask/never）；默认 Agent 预设 `upgrade`；`session-log-deepseek.enabled: false`；`transcriptView: standard`；**本轮新增** `dsh-hooks-claude-code` 桥（`configPath: C:/Users/ontod/.dsh/hooks.json`，`defaultTimeoutMs: 180000`） |
| `~/.dsh/hooks.json` + `~/.dsh/hooks/` | `Stop` → `scripts/dsh_hooks/stop_autosync.py`（仅 tick-stock-panel）；`PreToolUse` → `~/.dsh/hooks/browser_policy.py`（exit 2 拦截原生 Chrome/Edge headless，日志 `~/.dsh/hooks/browser-policy.log`） |
| `D:\Explore\DSH\scripts\run-web.cmd` | 启动参数：`DSH_PERMISSION_MODE=workspace-write`、`DSH_TELEMETRY_MODE=DISABLED`、`DSH_HOME=%USERPROFILE%\.dsh`；**本轮新增**清空 `PYTHONPATH` / `CODEBUDDY_SAFE_DELETE_*`，PATH 前置系统 Git（`C:\Program Files\Git\cmd`、`bin`） |
| `~/.dsh/.env` | 与 `env.example` 相同（无实际 key；key 走 `~/.dsh/.credentials.yaml` 或环境变量）；`DSH_*` 不能写在此处 |
| `~/.agents/skills/` | 全局技能：`ego-browser`（junction → `~/.local/share/ego/ego-skills`）、`autoglm-browser-agent`；会话技能目录另有内置 `diagnose-windows-sandbox-acl` |
| `~/.dsh/AGENTS.md` 优先级 | 项目 `AGENTS.md` 在其上追加；冲突时项目文件优先 |

### 2.2 DSH 默认 / 可选模式（`D:\DSH\Default\`）

| 模式 | 预设 id / 安装 | 规则要点 |
|---|---|---|
| **问题升级（web 默认）** | `upgrade`，`D:\DSH\Default\upgrade-mode\` | persona 逐字保留用户“默认全局提示词”：先向上追溯真实结果 → 向下用顶级专业方法 → 横向迁移 → 攻击前提 → 探索新知识 → 独立外部验证 → 重新定义任务（9 项）；执行约定：每个实质任务先跑协议、四类限制区分、外部验证优先、长任务落文件；工具集与 `standard` 一致，仅 persona 不同 |
| 信息处理 2.0 | `intel`，`D:\DSH\Default\intel-mode\`；技能 `research-pipeline` / `evidence-ledger` / `second-order-processing` / `report-qc` / `industry-teardown` | 结论强度 = min(层级上限, 代理上限, 独立性上限, 缺失类型上限, 可比较性上限)；缺失二分 retrieval/absent；方向≠幅度；权威≠直接；独立=原始生成过程；L0–L3 不跳级；G1–G5 五道门；交付前 `audit.mjs` 退出码 0 才算报告；三级置信并列 |
| 炒股模式 | `stock`，`D:\DSH\Default\stock-mode\`；技能 `stock-playbook` | 四条硬规则：不编数据（真实取数+来源/时间）、先风险后收益（方向/触发/失效/仓位/最大回撤）、不给确定性承诺不代下单（个股带风险提示）、拒绝内幕/操纵/保收益/杠杆推荐；取数用工作区 PowerShell 打公开接口，Web 检索给链接；结论必须可执行 |

### 2.3 项目规则（仓库内）

| 位置 | 规则内容 |
|---|---|
| `AGENTS.md` | 必读 `CONTRIBUTING.md`、`docs/secondary-development.md`、`docs/ui-design-language.md`；先理解调用链再改；最小改动；不覆盖已有修改；以实际验证为准；**本轮新增**：先读 `docs/agent-memory.md`、浏览器走 ego-browser、Git 规则迁到 DSH |
| `CONTRIBUTING.md` §13（+ 中文对应段） | agent 行为规则：先读后改、先计划、不把猜测当事实、不跳过复现/根因/回归、删除/迁移需确认、**commit/push 托管给 `git_autosync.py`**、不覆盖并发修改、不虚构结果、PR 审查先报问题按严重度、完成后检查 diff/status |
| `CONTRIBUTING.md` §14 | DCO（`Signed-off-by`，autosync 已带 `-s`）+ 贡献再许可授权；历史贡献保持 MIT |
| `docs/ui-design-language.md` | 页面外壳 `PageFrame`/`PageHeader`、`Tabs`、`Panel`/`SectionHeading`、状态色与字号刻度的唯一来源；组件在 `frontend/src/components/ui/` |
| `docs/secondary-development.md` | 二次开发 / 前端插槽 / 后端可替换 / 扩展注册 / 上游兼容的已实现能力与目标契约区分 |
| `docs/agent-memory.md` | **本轮新增**：WorkBuddy 记忆蒸馏（数据表口径、调度判据、ETF/生命周期、研究裁决、易复发、交接遗留） |
| `.gitignore` | 忽略 `data/**`（只放行少量证据 JSON）、`.env`、`.workbuddy*/`（仅兼容旧会话）、**新增 `.dsh/`**、`.pytest_tmp/`、`.junit*.xml`、`.chrome-cdp*/`、`.worktrees/`、`.tmp/ui-audit/` 等 |
| `.env` / `.env.example` | 相同；`.env` 不入库 |
| 测试报告口径 | `pytest --junitxml` 只写 `.pytest_tmp/`；不写根目录/`backend/` |
| Git 规则 | 会话开始 `git_autosync.py --install --status`；交付前写 `.dsh/autosync/commit-msg.txt` 再跑 `git_autosync.py`；不手写 add/commit/push；退出码 2 修根因不 `--force`；快照 `refs/autosync/checkpoints` |
| 工具链 | 容器 `TickFlow_Stock_Panel:3018`；pytest 基线 43 failed / 5931（12-12）；前端 vitest 长期 1 红；详见 `docs/agent-memory.md` |

### 2.4 WorkBuddy 侧规则（迁移来源）

| 位置 | 内容 | 处置 |
|---|---|---|
| `~/.dsh` 之外的 `~/.wb-switch/hook.sh` + `~/.workbuddy/settings.json` hooks | `Stop`/`FinalStop` → autosync；`PreToolUse` → `~/.workbuddy/hooks/browser-policy.sh` | Stop 段保留为回退（调用同一脚本）；浏览器策略迁到 DSH PreToolUse |
| `~/.workbuddy/hooks/browser-policy.sh` | 禁止绝对路径 `chrome.exe`/`msedge.exe`/`brave`/`chromium` + headless/screenshot 等；只读命令放行；日志记录 12 次 DENY（最近 2026-12-15 12:22） | 已迁移为 `~/.dsh/hooks/browser_policy.py`，写入 `~/.dsh/hooks.json` |
| `~/.workbuddy/settings.json` | `sandbox.orderedRules`：150+ 条文件预设规则（命令/网络规则为空）、`extraAllowWrite`；`securityReview`：modelBehaviorReview/riskContentProtection 关闭，assistedApproval silent；`claw` 微信通道；`variantModels.lite`；`skillOverrides`（task-implement 仅用户可调用） | 属于 WorkBuddy 自身沙箱/插件设置，不迁移；DSH 用自己的 sandbox/permission/hooks |
| `~/.workbuddy/user-*-personal/{SOUL,IDENTITY,USER}.md`、`BOOTSTRAP.md` | 通用个人助手模板，**未填写实质规则**（仅 `72618c24`/`dd9e755d` 的 SOUL 较长，仍是模板） | 不迁移（无实质内容）；归档中保留了旧技能与记忆 |
| `~/.workbuddy/skills/` | `ego-browser`（junction 到 `~/.local/share/ego/ego-skills`，DSH 已共享）、`problem-escalation`、`task-implement`、`vid-transcript` | 3 个用户技能归档到 `_archive/.../workbuddy-skills/`；`problem-escalation` 已由 DSH `upgrade` 模式的 persona 覆盖；ego-browser 已在 DSH 全局技能 |
| `.workbuddy/memory/` | `MEMORY.md`（硬约束蒸馏）+ 40 天每日记忆（2.1 MB）+ 5 个 automation 记忆 + 归档版 | 蒸馏进 `docs/agent-memory.md`；原始全部归档到 `_archive/.../memory/` |
| WorkBuddy automations | 13 条（见 §3.4 与 `docs/workbuddy-automations.md`） | 2 条 2027 任务暂停；全部 prompt/rrule 已归档成文档；不自动重建 |

### 2.5 冲突与裁决

| 冲突/异常 | 发现 | 处理 |
|---|---|---|
| 权限口径 | `~/.dsh/AGENTS.md` 写 `workspace-write + ask`，但 web profile `permission.defaultPreset` 是 `danger-full-access`（且当前会话也是） | 已改回 `workspace-write`；**新会话/重启后生效**，当前会话仍按旧权限运行 |
| 工作区路径 | `~/.dsh/AGENTS.md` 写 `D:\Explore\*`，实际工作区已迁到 `D:\DSH\*`（DSH 部署仍在 `D:\Explore\DSH`） | 已更正 |
| WorkBuddy 环境注入 | 当前 DSH 进程继承了 WorkBuddy 的 `PYTHONPATH=...\safe-bin`（Python 删除走它的回收站/批量审批 shim）与 `CODEBUDDY_SAFE_DELETE_*`；并继承了 PortableGit/Python PATH（`git`/`python`/`sh` 都先命中 WorkBuddy） | `run-web.cmd` 已清空这些变量并把系统 Git 前置；**重启 DSH 后生效**。这解释了当前会话里 pytest 退出码 1 但 19/19 用例全过——是批量删除 guard 的退出码，不是测试失败 |
| WorkBuddy 2027 定时任务 | `next_run_at=2026-12-07` 与 `scheduled_at=2027-01-05` 不一致；WorkBuddy 仍在运行，存在被调度器误触发风险 | 已在 WorkBuddy 库置 `PAUSED`、`next_run_at=NULL`（DB 备份在归档） |
| 旧 `.workbuddy/tmp/v13b_baseline` 被文档引用 | `docs/decision-target-prereg.md` 3 处、测试注释 1 处 | 基线迁到 `docs/archive/v13b-baseline/`（6 个 txt + README），引用同步更新 |
| 旧 `.workbuddy/memory/MEMORY.md` 被 `docs/structural-edge/cost-vs-return.md` 引用 | 2 处 | 改为指向归档与 `docs/agent-memory.md` |
| `.workbuddy/tmp` 中未归档的临时输入 | 如 `auction_burst.jsonl`（`analysis/_diag_auction_indicative.py` 的 `--frames` 默认值）、`_diag_panel_dup_key.py` 的 `dupkey` 工作目录 | 随全量清理删除；诊断复跑时需显式传新采集的 `--frames`/工作目录（脚本历史注释里的 `.workbuddy/tmp` 仅作出处说明，保留） |

## 3. 已完成的迁移动作

### 3.1 记忆与知识
- `docs/agent-memory.md`：由 `.workbuddy/memory/MEMORY.md` 蒸馏；保留数据口径、容器/测试基线、调度/ETF/生命周期/研究裁决/易复发约束；更新 git 路径与 DSH 说明；新增「交接遗留」。
- `docs/archive/v13b-baseline/`：v13b 探索段基线 6 个文件 + README；原路径引用已更新。
- `docs/workbuddy-automations.md`：13 条 automation 全量一览 + 5 条运维型任务完整 prompt + DSH `schedule_create` 重建示意。
- 原始每日记忆、`MEMORY-archive-*`、5 个 automation 记忆、旧技能、junit 归档、browser-policy 脚本/日志、automation DB 导出与备份：`D:\DSH\_archive\workbuddy-2026-12-15\`。

### 3.2 Git 自动同步（WorkBuddy → DSH）
- 状态目录：`.workbuddy/git/` → `.dsh/autosync/`（日志/锁/`state.json`/`last-message.txt` 整体迁移，`.gitignore` 新增 `.dsh/`）。
- 快照引用：`refs/wb/checkpoints` → `refs/autosync/checkpoints`（`git update-ref` 迁移，340 条保留，旧引用删除）。
- Stop 钩子：`~/.dsh/hooks.json` 的 `Stop` 条目 → `scripts/dsh_hooks/stop_autosync.py`；脚本读 DSH 事件 JSON 的 `cwd`，只有会话 cwd 位于本仓（且不在 `.worktrees/`）时才调用 `git_autosync.py --hook`；恒 exit 0，不打断会话。
- 旧 WorkBuddy 的 `~/.wb-switch/hook.sh` Stop 段**保留**（仍调用同一脚本，作为回退）；`--uninstall` 现在只摘 `~/.dsh/hooks.json` 的 Stop 条目，不碰 PreToolUse 等条目。
- `git_autosync.py --install`：装 git hooks + 写/更新 `~/.dsh/hooks.json` 的 Stop 条目；若 web profile 未挂桥会给出提示。`--status` 显示 post-commit / DSH Stop / 桥 / 快照。`--uninstall` 只摘自己的 Stop 条目；坏的 `hooks.json` 会拒绝覆盖而不是清空。
- git 钩子：pre-commit 仍跑 `check_analysis_untracked.py`（`analysis/` 未入库 `.py/.md/.json` 阻断）；post-commit 仍推送；关闭推送的环境变量从 `WB_AUTOSYNC_NO_PUSH` 改为 `AUTOSYNC_NO_PUSH`，钩子标记升到 v4。
- 测试：`backend/tests/test_git_autosync.py` 更新并新增 DSH hooks 幂等/保留他人条目/坏 JSON 拒绝/Stop 作用域 4 类覆盖。

### 3.3 浏览器规则
- 从 `~/.workbuddy/hooks/browser-policy.sh` 移植为 `~/.dsh/hooks/browser_policy.py`：
  适配 DSH 工具名（`pwsh`/`bash`/`PowerShell` 等）与 `tool_input.command`；只读命令白名单放行；命中则 stderr 给理由并 **exit 2**（DSH bridge 视为 block），日志写 `~/.dsh/hooks/browser-policy.log`。
- 在 `~/.dsh/hooks.json` 的 `PreToolUse` 挂载；项目 `AGENTS.md` 与 `~/.dsh/AGENTS.md` 同步写明规则。

### 3.4 WorkBuddy 定时任务
- 2 条 2027-01-05 生效的周期任务置 `PAUSED`、`next_run_at=NULL`：
  - `ef0accd1` 01-05 盯行业 dd（工作日 15:30）
  - `72a57925` 01-05 开盘盘中预览（工作日 09:35）
- 其余：4 条过期一次性任务仍 `ACTIVE`（`next_run_at=NULL`，不会重跑）；3 条周期任务（面板停摆闹钟、行业 ETF 盘后扫描、季度十大股东刷新）原本就是 PAUSED/软删除，保留原状。
- 完整 prompt/rrule 见 `docs/workbuddy-automations.md`；DB 备份 `workbuddy.db.before-pause-20261215` 与导出 `automations-export-20261215.json` 在归档目录。

### 3.5 全局与启动脚本
- `~/.dsh/AGENTS.md`：更新工作区/权限/浏览器/hooks/技能/默认模式，记录归档位置与 PATH 坑。
- `~/.dsh/profiles/web/cordis.patch.yml`：`defaultPreset` → `workspace-write`；新增 `insert: hooks-claude-code`。
- `D:\Explore\DSH\scripts\run-web.cmd`：清空 `PYTHONPATH`、`CODEBUDDY_SAFE_DELETE_*`，系统 Git 前置。
- `D:\Explore\DSH\docs\tuning-log.md`：新增 §9 记录本次迁移、依据、验证与回滚。

## 4. 验证（实际命令与结果）

| 验证 | 命令 | 结果 |
|---|---|---|
| autosync 安装/状态 | `backend/.venv/Scripts/python.exe scripts/git_autosync.py --install --status` | 仓库钩子已安装；DSH Stop 已写入 `~/.dsh/hooks.json`；`--status` 显示 `post-commit ✓  DSH Stop ✓  桥 ✓  快照 refs/autosync/checkpoints 共 341 条`（迁移的 340 条历史 + 本次提交新增 1 条） |
| DSH 组合配置 | `dsh --profile web --dump-config` | 含 `- id: hooks-claude-code`（configPath hooks.json）与 `defaultPreset: workspace-write`；无报错 |
| hooks 配置合法性 | `json.load(open('C:/Users/ontod/.dsh/hooks.json'))` | `{'Stop': 1, 'PreToolUse': 1}` |
| 浏览器策略 | 3 个样例 stdin 调 `browser_policy.py` | Chrome headless 样例 exit 2（stderr 给出理由）；`ls Chrome 目录` exit 0；非 shell 工具 exit 0 |
| 自动同步回归 | `backend/.venv/Scripts/python.exe -m pytest backend/tests/test_git_autosync.py -q --junitxml=.pytest_tmp/junit_migration.xml` | **19 passed / 0 failed / 0 errors**（junit：`.pytest_tmp/junit_migration.xml`）。进程退出码 1 来自继承的 WorkBuddy 批量删除 guard（`SAFE_DELETE_BULK_CONFIRM_REQUIRED`），不是用例失败；已在 `run-web.cmd` 去耦，重启后应消失 |
| analysis 出处守卫 | `backend/.venv/Scripts/python.exe scripts/check_analysis_untracked.py` | exit 0（干净） |
| 清理后状态 | `git status --ignored --porcelain`、`git worktree list` | 根目录无 workbuddy/junit/chrome 残留；ignored 仅 `data/`（727）、`frontend/`（66）、`backend/`（33）、`analysis/`（8）、`reports/`（4）、`scripts/`（2）、`.dsh/`、`.env`；worktree 只剩主检出 |
| WorkBuddy automation | 只读查询 `~/.workbuddy/workbuddy.db` | 2 条 2027 任务均为 `PAUSED`、`next_run_at=None` |

> 说明：DSH hooks 桥与权限默认值是**进程级/新会话**生效；当前正在运行的 `dsh web` 仍是旧进程（旧权限、旧环境变量、未加载 hooks）。本次验证了组合配置与脚本本身，未重启服务（避免中断当前会话）。**重启后请再确认一次**：新会话的权限应显示 workspace-write，且一次有改动的回合结束后 `.dsh/autosync/autosync.log` 出现 `hook` 记录或提交成功。

## 5. 需要你做的 / 未完成

1. **重启 DSH Web** 使新配置生效（任选）：
   - `D:\Explore\DSH\scripts\stop-dsh.ps1` 然后 `start-dsh.ps1`（或任务计划里重启 `DSH-Web`）；
   - 重启会短暂中断网页与当前会话；会话记录会保留，重新打开即可。
   - 重启后新建会话，确认权限预设是 `workspace-write`，并做一次小改动看 Stop 钩子是否自动提交（或 `--status` 看日志）。
2. **退出/重启 WorkBuddy 应用**（或至少确认它已加载暂停状态）：当前数据库已置 PAUSED，但运行中的应用可能缓存旧任务；建议退出 WorkBuddy 后不再用它打开本仓。
3. **2027 两条 dd 监控任务**：DSH weekly 日程无起始日；若现在创建会立即开始投递。建议 2027-01-04 之后在**专用会话**重建（全文见 `docs/workbuddy-automations.md`）。是否重建由你决定。
4. **可选清理**：`~/.workbuddy/`（7.5 GB）、`~/.wb-switch/`（2.8 MB）、归档内 `trash/`（`.chrome-cdp5`）不再需要后可删；旧 WorkBuddy Stop 钩子（`~/.wb-switch/hook.sh`）若确定不再用 WorkBuddy 可移除。
5. **交接遗留**（未做事项）已列在 `docs/agent-memory.md` 末尾：ETF 历史基线/证据分层、单主题历史统计、生命周期 θ 顶底不对称、波动率归一化阈值、`/etf-lifecycle` 301 与页面视觉验收等。
6. **旧诊断脚本的临时输入**：`analysis/_diag_auction_indicative.py` 默认 `--frames` 指向已清理的 `.workbuddy/tmp/auction_burst.jsonl`；复跑时请显式传新采集的 frames 路径（`_diag_panel_dup_key.py` 的 `dupkey` 目录同理）。
7. 本机 PATH 里 WorkBuddy 的 PortableGit / Python 条目仍在；本轮通过 `run-web.cmd` 前置系统 Git 与显式 venv 路径规避。彻底卸载 WorkBuddy 后建议检查 `git`/`python`/`sh` 解析到系统版本。

## 6. 回滚

- **DSH hooks**：从 `~/.dsh/profiles/web/cordis.patch.yml` 删除 `insert: hooks-claude-code` 段；删除 `~/.dsh/hooks.json`（或只留 PreToolUse）；重启 `dsh web`。
- **权限**：`permission.defaultPreset` 改回 `danger-full-access`。
- **启动脚本**：去掉 `run-web.cmd` 中 `PYTHONPATH`/`CODEBUDDY_*` 清空与 PATH 前置。
- **autosync**：`git_autosync.py --uninstall` 只摘 DSH Stop 条目；需回退名称时可把状态目录迁回 `.workbuddy/git`、`git update-ref refs/wb/checkpoints refs/autosync/checkpoints` 后删除新引用（本次未保留旧引用）。
- **清理**：已删除的临时目录不可回滚；原始记忆/automation/技能/junit/v13b 在归档目录；`.workbuddy` 的 `tmp` 与截图未全部归档（按全量清理决策删除）。
- **WorkBuddy 自动化**：DB 备份 `D:\DSH\_archive\workbuddy-2026-12-15\workbuddy.db.before-pause-20261215`；需恢复时退出 WorkBuddy 后覆盖回 `~/.workbuddy/workbuddy.db`（或用 SQL 把两条改回 ACTIVE 并设置 `next_run_at`）。

## 7. 归档清单

`D:\DSH\_archive\workbuddy-2026-12-15\`（12.5 MB）：

- `memory/`：`MEMORY.md`、40 天每日记忆、`MEMORY-archive-*.md`、`automations/<id>/memory.md`（56 文件，2.1 MB）
- `v13b_baseline/`（6 txt；另与 `docs/archive/v13b-baseline/` 同源）
- `superseded/`（`cash_leg_orders.py`、`runbook-cash-leg.html`）
- `workbuddy-ai-memory/`（2026-11-04..09 旧记忆）
- `workbuddy-hooks/`（`browser-policy.sh` + `.log`）
- `workbuddy-skills/`（`problem-escalation`、`task-implement`、`vid-transcript`）
- `junit-archive-20261130/`（2026-11-30 的 junit 归档）
- `automations-export-20261215.json`、`workbuddy.db.before-pause-20261215`
- `archive-market-state-2026-11-29.md`
- `trash/.chrome-cdp5/`（最后一个 Chrome 配置目录，可删）
