# 逐阶段工作流

> 目录：前置参数化 · Phase 0 依赖预检与断点初始化 · Phase 1 只读盘点 · **Phase 1.5 压缩包只读探查** · Phase 2 定规则 · Phase 3 分析与去重 · **Phase 3.5 残本与临时文件对账** · Phase 4 阅读理解分类 · Phase 5 干跑与落盘（含流式抽取） · Phase 6 一致性与清单 · Phase 7 删除前校验与删除 · 每阶段断言 · 长任务的断点与批后动作 · 分批次的增量原则

所有脚本位于 `scripts/`。从实战复制的脚本带原批次硬编码路径，用于新批次前必须改造。

## 前置：参数化新批次

```bash
python scripts/bootstrap_workspace.py --work <工作区> --roots <源目录1> --roots <源目录2> --library <成品根目录>
```

产出：`00_manifest/`、`01_queue/`、`logs/`、`state.sqlite`（按 `schema.md` 建表）。随后修改其余脚本顶部常量：

- `organize_lite.py`：`ROOTS`、`LIBRARY`、`WORK`、`MANIFEST`、`QUEUE`、`LOGS`、`DB`、`COPY_PARTITION`、`WORKERS`、`JACCARD_THRESHOLD`
- `refine_uncat.py` / `rebuild_structure.py` / `relocate.py` / `rebuild_manifest.py` / `verify_before_delete.py` / `delete_f_sources.py` / `final_check.py`：工作区、成品目录、数据库与清单路径
- 分类词表与目录映射按新批次的题材调整

**所有写操作脚本先置 `DRY_RUN = True` 或 `MODE = 'precheck'`，确认后才改。**

## Phase 0 · 依赖预检与断点初始化（只读）

```bash
python scripts/check_prerequisites.py --roots <源目录1> --roots <源目录2> \
  --library <成品目录> --work <工作区> --need-pdf --estimate-size --probe-write
```

退出码 0 = 可开工，1 = 有阻塞项，2 = 仅警告。缺 PDF 后端时先 `pip install pymupdf`（备选 `pip install pypdf`）。

随后把分类词表、目录映射、判定脚本当作**规则版本**注册进 checkpoint：

```bash
RULES="scripts/organize_lite.py scripts/refine_uncat.py scripts/delete_f_sources.py"
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES --status
```

规则文件任一内容变化 → `rules_hash` 变化 → 旧 checkpoint 自动作废，避免新旧规则结果混在一批里。详见 `checkpoints.md`。

## Phase 1 · 只读盘点

```bash
python organize_lite.py inventory
```

产出 `00_manifest/inventory.csv`：逐文件记录 src_path、扩展名、大小、mtime。附带统计总文件数、总大小、扩展名分布、疑似非小说数量。

要点：只扫描用户明确指定的源目录；不碰边界外目录；确认是否有 PDF/其他格式，决定是否需要 `pdf_triage.py`。**压缩包在此只算一个文件，不打开、不解压、不执行。**

## Phase 1.5 · 压缩包只读探查（有压缩包时必做）

```bash
python scripts/archive_probe.py --roots <源目录> \
  --out-dir <工作区>/00_manifest --full --sample 30 --free-gib <目标盘可用 GiB>
```

产出 `archive_probe.json`（每包汇总）与 `archive_entries.csv`（逐条目：archive / entry / size / csize / method / encrypted / name_encoding / crc）。规范见 `archives.md`。

要点：
- 只读 central directory，**解压后总量以实测为准**，不要信包文件名里的「解压 640G」。
- `解压后总量 > 目标盘可用 × 0.7` → 判定「必须流式抽取」，禁止 `extractall()`。
- 加密条目、分卷、`.exe` 自解压包单独标记；自解压包只读解析，**绝不运行**。
- 抽样读包内前 2 MiB 统计内容编码（BOM / UTF-16 / GBK / UTF-8），不要把 UTF-16 当 UTF-8。
- 报告给用户确认后才允许进入写阶段。

**断言**：包数 = 盘点中压缩包数；条目 CSV 行数 = 各包条目数之和；每个加密/超大/越界条目都有标记；空间结论明确；源文件 SHA256 未变。

## Phase 2 · 定规则

基于盘点结果向用户确认：分类体系、终局目录树（含空脚手架）、版权处理、非小说处置、是否允许自动归类。参考 `schema.md` 的 7 大类模板。**此时仍不改任何文件。**

## Phase 3 · 分析与去重

```bash
python organize_lite.py analyze
python organize_lite.py dedupe
```

- `analyze`：提取标题、作者、`# 类别:` 头、YAML `source:` 原始路径、正文字数/章节数/中文占比/乱码率/广告密度/质量分，判定 `is_novel` 与 `exclude_reason`。
- `dedupe`：min-k 签名找候选 → 同名规范化候选 + 指纹倒排候选 → 逐对读正文算精确 Jaccard（阈值约 0.78，同名放宽到 0.55）→ 标记 `kept` 与 `group_id`。

注意：不要只依赖 LSH 分桶匹配 min-k 签名（实战中因此只找到 69 组，改为双路候选后得到 1,280 组 / 2,871 本）。

## Phase 3.5 · 残本与临时文件对账（有 `.tmp` / `.part` / 0 字节 / 断头文件时必做）

```bash
python scripts/audit_text_health.py --roots <源目录> --ext .txt,.md --out health.csv
python scripts/compare_texts.py --pairs tmp_pairs.csv --out tmp_cmp.csv
python scripts/verify_stage.py --stage 3.5 --work <工作区> --roots <源目录> \
  --library <成品目录> --frag-manifest <碎片分桶.csv> --cmp tmp_cmp.csv \
  --tmp-log <覆盖日志.jsonl> [--max-loss 0.02]
```

`verify_stage --stage 3.5` 期望的两份产物格式：

| 文件 | 必需列 |
|---|---|
| 碎片分桶 CSV | `path`, `bucket` ∈ `A_apply` / `B_dup` / `C_review` / `D_nopair`（可用 `--buckets` 自定义） |
| 覆盖日志 JSONL | `path`, `result`, `chap_before`, `chap_after`, `bytes_before`, `bytes_after` |

它检查五件事：空白桶为 0、桶名都在允许集合内（拼错会让统计悄悄漏项）、清单覆盖磁盘上全部碎片、覆盖项章节数无一减少且字数损失 ≤ `--max-loss`、成品库零残留碎片。

`.tmp` 往往不是垃圾，而是「已下载但被中断」的第二份副本，可能比现有成品更干净。**先配对，再定生死**：

1. 按 `去掉扩展名` 与现有成品配对，得到 `tmp_pairs.csv`（列 `a,b`）。
2. `compare_texts.py` 判定：`identical` → 冗余，可进待删；`a_superset/b_superset` → 大的一侧是候选 keeper；`different` → 两本不同的书，进人工。
3. 候选覆盖前跑三项断言：**广告标记数下降、章节数不减、有效字数损失在额度内**（见 `to_txt.md`）；覆盖前 `copy2` 备份，日志记 `new_sha` + `backup_sha`。
4. 只有「配对为冗余」或「覆盖已校验通过」的源副本才进待删清单，其余保持原位。

**断言**：`verify_stage --stage 3.5` 全绿——`A+B+C+D = .tmp 总数`、无空白桶、清单覆盖磁盘全部碎片、覆盖项章节数无一减少且字数损失 ≤ `--max-loss`、库内 `.tmp` 归零。

## Phase 4 · 阅读理解分类

- 证据优先级与词表护栏见 `classification.md`。
- 首次分类在 `organize_lite.py` 内完成；`reclassify.py`（原工作区脚本，未随 skill 分发）可用 `o.classify(rel, stem, body, None, head)` 重算全库（读全文让中段采样生效）。
- 疑难/未分类用 `refine_uncat.py` 二次细分：先 `DRY_RUN = True` 看分布与抽样样本，修误判，再置 `False` 执行。
- 作品级合并：生成 `work_id`，同组内按 `quality` / `garbled` / `word_count` / `chapter_count` 比质量，只打标记，不删不改现有文件。
- 包内条目与外部文件**同池**参与上面三步；先给主库加 `source_kind / archive_path / entry_name / entry_crc / entry_encoding`（改库前 `cp state.sqlite state.sqlite.bak`）。幂等键 = `archive_path + entry_crc + rules_hash`。

## Phase 5 · 干跑与落盘

```bash
python organize_lite.py plan      # 生成 01_queue/plan_latest.csv
python organize_lite.py apply     # 跨盘复制 + 逐本 SHA256，写 00_manifest/manifest_final.csv
python rebuild_structure.py       # 按终局结构归位（先 DRY_RUN）
python relocate.py                # 同盘移动归位（必要时）
```

- 复制用 `shutil.copy2`，逐本对比源与目标的 SHA256，失败写入 `copy_failed.csv`。
- 归位时冲突用唯一后缀（如 `__2`）落位，绝不覆盖；**必须同步更新数据库中的 `dst_path`**。
- 归位后立刻核对数据库路径与磁盘文件是否一一对应。

**压缩包 keeper 的流式抽取**（独立于上面的复制，默认 dry-run）：

```bash
python scripts/archive_extract.py --probe <archive_probe.json> \
  --entries <archive_entries.csv> --keeper <keeper.csv> \
  --out-dir <staging 或成品目录> --work <工作区> --rules <规则文件> \
  --limit 200 --apply
```

只写 keeper 条目、编码归一、逐条 SHA256 + 回读断言、checkpoint 幂等；原压缩包全程不动，结束后再验一次原包 SHA256。绝不整包解压，绝不运行 `.exe`。详细护栏见 `archives.md`。

**空间不足 / 替换项 / 试点源残留**：源与成品同盘且目标盘剩余 < 待入库体积时走滚动模式（复制一批→校验→写台账→删该批源→下一批，批间核对空间增量）；"用更全版覆盖库内旧版"的替换项走独立分支（旧版入隔离区→写新版→校验→旧记录按 normcase+normpath 标 `replaced`），不能被通用 `dest_exists_skip` 跳过；试点批 `--no-purge` 的源、以及停在 `_staging` 未归位的转换产物，必须在入库阶段单独归因补归位/补删。完整规范见 `SKILL.md` 的 Phase 5.5。

## Phase 6 · 一致性与清单

```bash
python rebuild_manifest.py   # 扫描成品 .md 算 SHA256 反查数据库，重建 manifest
python organize_lite.py report
```

校验点：磁盘文件总数 = `kept=1 AND is_novel=1` 行数 = manifest 行数；数据库每条 `dst_path` 都存在；无空目录、无旧题材目录残留。

## Phase 6.5 · 账实对账（库经过多轮搬移/替换后必做）

```bash
python scripts/reconcile_ledger.py --db <工作区>/state.sqlite --library <成品目录> \
  --roots <源目录> --out-dir <工作区>/00_manifest --report-out <工作区>/00_manifest/对账.md
```

产出：`recon_ledger_rows.csv`（逐条归因）、`recon_ghost.csv`、`recon_unregistered.csv`、`recon_summary.json`。

归因六类：`on_disk` / `purged` / `ghost_src_missing` / `ghost_never_copied` / `ghost_target_missing` / 未登记。

三个必踩的坑，脚本已内建但要理解为什么：

| 坑 | 后果 | 正确做法 |
|---|---|---|
| 路径未 `normcase+normpath` | 「未登记 0」是假的（实际 38 个） | 比较前统一归一 |
| 用台账 `size` 算体积 | 07 区虚增 128 GiB（573.8 → 435.7） | 一律以 `stat` 为准 |
| 逐行 `WHERE dst_path=?` 查库 | 880 次查询被 SIGTERM | 先读成 set 再内存比对 |

校验点：`在盘登记 + 未登记 = 磁盘文件数`；每条幽灵都有归因，无 `unknown`；报告总体积与 `du` 差 <1%。

「库内有替代」脚本判不了（需要 `work_id` 聚合）：对 `ghost_target_missing` 用 `intake_recovered.py` 或 `compare_texts.py` 与同作品在盘文件复核，能对上就是正常合并。

## Phase 6.6 · 补录批次处置

出现 `_recovered_日期` / `_补下载` / `_final` 目录时：

```bash
python scripts/intake_recovered.py --src <补录目录> --library <成品目录> \
  --out-dir <工作区>/00_manifest                       # dry-run 出判定表
python scripts/intake_recovered.py ... --apply --quarantine <工作区>/_quarantine/retired
```

判定矩阵（`min_gain` 默认 1%）：

| 字数差 | 末章号 | 动作 |
|---|---|---|
| ≥ +1% | 更大 | `upgrade`（旧版必须先进隔离） |
| ≥ +1% | 不大于 | `review` 人工 |
| < 1% | — | `skip_dup` |
| 负 | 更小 | `skip_inferior` |
| 无同名 | — | `new` → 进 `<库>/_inbox/` |

两条护栏：`upgrade` 无 `--quarantine` 直接 exit 3 拒绝执行；`new` 不猜分类，统一进 `_inbox`。

校验点：判定总数 = 源文件数；每个 `upgrade` 记新旧字数与末章号；入库 SHA256 与源一致；`skip_*` 不动源。

现实基准：320 本 recovered 只留 23 本（20 新 + 3 升级：+28.2% / +7.3% / +2.7%），297 本纯冗余。

## Phase 6.7 · 章节碎片拼合

```bash
python scripts/merge_fragments.py --roots <碎片根目录> --library <成品目录> \
  --out-dir <工作区>/00_manifest                       # 出分组 + 排序预览
python scripts/merge_fragments.py ... --apply          # 才写 _merged/*.txt
```

流程：分组（一级子目录名 = 书名）→ **两级排序（父目录卷号 → 卷内序号）** → 库内是否有更全版（有则 SKIP）→ 拼合 → 相邻重复段剔除。

必看 `frag_order_preview.csv`：`ml.md` 必须排第 1，卷 1 的章节必须全在卷 2 之前。排序错了不要 `--apply`。

校验点：`A+B+C+singleton` 加总 = 组数；每组字数损失 <0.5%（超过就复核）；`vol_ok=0` 的组进人工不拼。

## Phase 7 · 删除前校验与删除

```bash
python verify_before_delete.py   # 全量双向 SHA256 → deletable_verified.csv + hold_problems.csv
python scripts/purge_files.py --mode probe --probe-dir <目标盘>/_purge_probe   # 必做：探测删除通道
python scripts/purge_files.py --mode delete --manifest deletable_verified.csv \
    --roots <源根目录> --batch 150 --log logs/purge.jsonl          # 先 dry-run，再加 --apply
python scripts/purge_files.py --mode verify --manifest deletable_verified.csv
python scripts/purge_files.py --mode recycle --drive G --manifest deletable_verified.csv  # 归属核验
python delete_f_sources.py       # 旧批次专用脚本，MODE=precheck → MODE=delete
python final_check.py
```

- `verify_before_delete.py`：F 源、E 副本、数据库记录三方哈希一致才写入白名单；异常进 `hold_problems.csv`。
- **删除通道必须先探测**：本机 `Remove-Item` 与 `os.remove` 都可能进回收站，命令成功但空间不动。`purge_files.py` 的四件套（probe → delete → verify → recycle）见 `safety.md` 第八节。
- `delete_f_sources.py` 预检项：路径在允许根目录内、不在禁止清单、不是目录、成品副本存在、大小一致、源已不存在但副本完好则归「无需删除」。
- **删除前的健康标签复验（凡清单里含"乱码/残次/扫描版"项必做）**：历史健康 CSV 的 `garbled` 标签可能来自旧版脚本的解码顺序 bug，不可直接当删除依据。逐本用穷举编码脚本复验（CJK 占比 / 替换符 / 章节数 / 尾部），把"编码问题"与"真残次（空壳 / 接口 JSON / HTTP 残留 / 灌水）"分开；完好 GBK 小说转 UTF-8 入库而非删除。见 `text_integrity.md` 第三节与 `pitfalls.md` 162。
- 执行：每批 100–200 个，批后复核，失败即停；只删除清单中的确切路径；只清理变空的目录。

## Phase 8 · 隔离区清空

三步不可跳：keeper 存活核验 → 隔离件在盘核验 → `purge_files.py` 分批清除。

```bash
python scripts/purge_files.py --mode probe --probe-dir <盘>/_purge_probe
python scripts/purge_files.py --mode delete --manifest q_inv.csv --batch 150 --apply
```

`q_inv.csv` 每条必须带「keeper 路径 + keeper 是否在盘 + keeper 字节数」，keeper 缺失的记录不能进清单。

校验点：keeper 存活率 100%；隔离区文件数 0、空目录 0；被清文件无一属于唯一副本。
- **释放空间只在「回收站条目核验归属 + 定向清空」之后才算数**；容量断言用 `shutil.disk_usage` / `fsutil volume diskfree`，不看 `Test-Path`。
- `final_check.py`：成品总数、数据库零缺失、白名单源残留 0、抽样 SHA256 正确、源目录保留数符合预期。

## 每阶段断言（失败就停在该阶段）

```bash
python scripts/verify_stage.py --work <工作区> --db <state.sqlite> \
  --library <成品目录> --roots <源目录1> --roots <源目录2> \
  --inventory <inventory.csv> --manifest <manifest.csv> \
  --whitelist <deletable_verified.csv> --expect-kept <应保留数> --stage 6
```

`--stage` 取 1 / 1.5 / 2 / 3 / 3.5 / 4 / 5 / 6 / 7，只跑该阶段适用的检查，不适用的输出 `SKIP`。全部只读，退出码 1 表示有 FAIL，不要带着不一致进入下一阶段。

## 长任务的断点与批后动作

- 每批大小 **100–200 个**，批前用 `--pending-out` 拿待办，批后用 `--mark` 写 done set。
- 批末重显 `成功 N / 失败 M / 剩余 K`，单本瞬时失败重试 1 次后标 `[✗]` 继续，**不回滚已完成项**；系统性失败立刻停机。
- 中断后不从头跑：`待办 = 全部 − done`。恢复前确认没有同名实例，恢复后跑 `--reconcile --sample 200`。
- 日志若最后一行损坏，用 `--repair --apply` 截断那一行再续跑，不要整份丢弃。

## 终局工序（**所有批次到齐之后**才跑，当前不执行）

顺序不可颠倒，且每一步都是独立的确认点：

```bash
# 1) 按作品打内容质量分、选 keeper（默认只读；--apply 只写两份 CSV）
python scripts/score_work.py --input candidates.csv \
    --out quality_score.csv --decisions work_decisions.csv \
    --rules <词表/阈值文件> [--apply] [--json]

# 2) 只把 keeper 转 txt（默认 dry-run；--apply 只写新 txt，绝不删源 md）
python scripts/to_txt.py --input keeper_list.csv --out-dir <成品目录> \
    --report to_txt_report.csv --rules <清洗规则文件> [--apply] [--json]
```

- 先审 `work_decisions.csv`：所有 `review` 组必须人工判定，**不许自动替换**；分差 < 8 分的组一律不自动定 winner。
- 再审 `to_txt_report.csv`：所有 `[✗]` 项列出原因，原文件保留、进人工队列；`OK` 项逐本核对章节数与首尾段。
- 第 3 步才是旧版淘汰：keeper 的 txt 校验通过 → 旧版移入 `_quarantine/retired/` → 出确切清单 + 加粗不可逆警告 + 用户明确确认 → 分批删除。
- 三个环节都传 `--rules`，规则改版后 checkpoint 自动作废，避免新旧规则的结果混在一起。

## 分批次的增量原则

- 新批次只做盘点、入库、打作品 ID 与质量标记，**不转也不删现有成品**。
- 统一格式转换与旧版本淘汰留到所有批次到齐之后一次性做。
- 每批次结束都刷新 manifest 与日志，保证任何时点都能反查。
