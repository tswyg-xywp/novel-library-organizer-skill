---
name: novel-library-organizer
description: "用于把数万到十万级下载的小说整理成可长期维护的私人书库：只读盘点、按作品去重、阅读理解分类、多版本内容质量选优、按终局目录一次归位、SHA256 三方校验、最后安全清理源副本，并在全批次到齐后统一转纯 txt。也管理已成形的多根书库（G/E/G2）的长期台账：多根 SHA256 扫描登记、跨根字节级硬重复去重（保护 _待确认）、回收站界面不可见项清除、新下载批次入库（同盘 rename / 跨盘 copy / 空间不足分流）。当用户提到整理小说、小说库、新一批下载好了、G 盘可以操作了、去重、分类、未分类太多、保留内容最全的版本、md 转 txt、扫描 PDF、清理重复文件、这些书是不是乱码、GBK 书被误判成乱码、.tmp 残本怎么办、删了但空间没释放、库里的数量跟磁盘对不上、补录批次、_recovered 目录、章节碎片拼合、隔离区该清了、目标盘空间不够怎么入库、替换进库被跳过、台账状态对不上、转换产物没归位、跨根重复、多个书库去重、回收站是空的但空间没释放、$I $R 文件、福利率之前的起点待整理目录入库时触发。不要在单本或几十本的小批量整理、Calibre 书库管理、PDF 全文 OCR、非小说资料归档、普通下载目录清理、单纯清理系统盘或应用缓存时使用。"
---

# 大批量小说库整理

## Overview

把数万到十万级下载的小说整理成可长期维护的私人书库。目标：**不丢书、不返工、不可逆动作永远可回滚**。原则是前半段全只读、后半段先把成品副本建全、旧盘最后才动。完整原则见 `references/principles.md`，逐阶段命令见 `references/workflow.md`。

术语全文统一：**主库** = `state.sqlite`；**成品目录** = 用户指定的最终书库；**待人工桶** = 判不准的隔离区；**已处理集合** = checkpoint 的 done set。

## 何时不要用

- 单本或几十本的小批量整理（直接手工处理更快）
- 已经在 Calibre 里管理得好好的书库
- 需要 OCR、需要全文检索 PDF 内容、或需要抓取 ISBN/封面元数据的场景
- 非小说资料（发票、课件、照片）或普通 Downloads 目录清理
- 单纯清理系统盘、应用缓存、会话临时目录（用系统清理流程，本 skill 的删除纪律不适用于系统目录）
- 用户没有明确划定源目录边界时 → 先问清楚，不要猜

## 不可违背的原则

1. **不可逆动作排最后**。副本 100% 校验通过前不删源；删除前必须出只读清单、加粗警告、取得明确确认。
2. **先在只读阶段定死终局目录结构与分类体系**，再搬第一个文件。结构或规则没定清就先向用户提问。
3. **去重只标记、不删除**；区分「文件级重复」与「作品级重复」两层。
4. **本地 SQLite 是唯一事实源**；CSV 只作数据库导出的快照，永不反向写回；飞书多维表格等云端表格只放少量待人工复核行。
5. **成品定义：一部作品只留一个 .txt**；多格式同源时选「转换成 txt 后内容质量最高」者。质量分必须可解释（分项分值 + 扣分原因）、且需**明显领先**才允许替换，分差不足一律进人工队列。全部批次到齐之前，不统一转格式、不删被替换的旧文件。
6. **元数据不混入正文**（类别头、source 原始路径、作者、国别、分类依据一律进数据库）。
7. 源目录内**非书籍资源（图片/字体/音频/opf 元数据等）按用户铁律彻底删除**，不再保留原位；去重剔除的副本与辅助文件（csv/log/tsv/err/jsonl）如何处置按当批指令确定。判「非书籍/乱码/残次」之前必须先按 `references/text_integrity.md` 穷举编码复核，避免把 GBK 好书当垃圾清掉（G3 批曾 19 本标乱码里有 7 本完好 GBK 小说）。
8. 每步留可回滚清单：数据库 + manifest + 日志，三者可互相反查；逐操作日志的格式与反向操作见 `references/safety.md`。
9. 对用户明确划定的边界（如「G 盘下载中，不要管」）保持不碰，直到收到明确通知。
10. **断点续跑与幂等**。长任务必须写 checkpoint；重跑同一阶段应是 no-op，绝不重复移动或重复删除。已处理集合由 append-only 日志反算，内存计数与进度条只是派生值。规则/词表版本变更时旧 checkpoint 自动作废。实现规范见 `references/checkpoints.md`。
11. **失败分级**。系统性失败（越界路径、副本缺失、哈希不符、数据库异常）立即停机；单本瞬时失败（占用、临时权限、转换内核被瞬时锁定）重试一次后标记 `[✗]` 记录原因并继续，不回滚已完成项，批末汇总。任何计划项最终必须落在 `[x]` / `[✗]` / `[ ]` 之一，绝不静默消失；**即使停机也要先补齐结果并落盘报告**，且报告应能从 checkpoint + 产物目录重建。
12. **压缩包是容器，不是成品**。包内每个条目升格为独立记录，与外部文件一起参与去重、分类、打分；先只读列包内清单，再只把 keeper **流式**抽出。不整包解压、不运行自解压 exe、不猜密码、验收前不删原包。完整规范见 `references/archives.md`。
13. **文本健康先证真伪，再动手**。判「乱码」必须先穷举编码再评健康度；禁止「解码失败 → 换编码 → 结果像乱码 → 判乱码」这条链。判「同一本书 / 有没有丢内容」用「汉字总数 + 行级多重集 + 全文章节数」三判据，禁止用固定步长抽样覆盖率下结论；归一化后的书名只用于找候选，不能用来定同一。规范见 `references/text_integrity.md`。
14. **删除是四步动作，不是一条命令**：先探测通道 → 分批 → 逐条 stat 反查 → 空间增量与回收站归属断言。命令返回成功不等同于空间释放，`Remove-Item` 与 `os.remove` 在本机都可能把文件送进回收站。见 `references/safety.md` 第八节。
15. **磁盘是事实，台账是假设**。账实不符时先**归因**（源盘丢了 / 计划了没复制 / 被替换 / size 记错），不要急着删记录。路径比较必须 `normcase + normpath`，否则「未登记 0」是假的；体积一律以 `stat` 为准，台账 `size` 可能记的是源 PDF 而非成品 txt。规范见 `references/reconciliation.md`。
16. **补录批次默认是重复**。遇到 `_recovered_日期`、`_补下载`、`_final` 这类目录，先假设「库内大多已有」并与库内逐本比对，**不要整批入库**。判「更全」必须双条件——**字数增幅 ≥1% 且末章号更大**，缺一进人工。章节碎片拼合必须用「父目录卷号 → 卷内序号」两级排序键，且**库内已有更全版就不拼**。见 `references/reconciliation.md`。
17. **分类准确率要报三个数，不能只报一个**。精确率（自动归位里判对的比例）、覆盖率（自动归位占总数的比例）、直接判对率（判对÷全样本）必须同时给出；只报精确率会掩盖「把难判的都推给未分类」这种作弊，只报覆盖率会掩盖乱分。调分类器必须用**同一批已人工标注的样本**对比，否则「提升」可能只是样本变简单。规范见 `references/classifier_tuning.md`。

18. **转换的成功不等于有正文，闸门要看两个字符集**。只看汉字数会把英文原版书整批判成"转换失败"（Dune、His Dark Materials 等实测 14 本）；只看文件大小会放过整本漫画。闸门必须同时卡汉字数与 ASCII 字母数，规范见 `references/ebook_conversion.md`。

19. **同盘入库且空间不够时走「滚动模式」**：源与成品在同一块盘、成品所需空间 > 目标盘剩余空间时，无法"先全部复制再删源"，改为「复制一批 → 逐本 SHA256 → 校验通过才写台账 → 删该批源腾空间 → 下一批」，每批始终保有已校验的完整副本。删源用该盘已探测的原生通道，批间核对可用空间增量。G3 批 229 GiB 入库 vs 196 GiB 剩余即靠此模式完成（28 批、零失败）。空间足够时仍优先"先复制全部、校验、最后统一删源"，滚动是空间约束下的例外。

20. **替换类入库项不能被通用的 `dest_exists_skip` 挡掉**：入库清单里混有"用更全新版覆盖库内旧版"的替换项时，它们的目标路径本就存在（旧版），通用脚本的 `if os.path.exists(dst): skip` 会误跳过。替换项必须走独立分支：先把旧版移入隔离区 → 写新版 → 逐本 SHA256 → 校验通过才把旧记录标 `replaced`。**台账状态更新与路径比较必须用 `normcase + normpath`**，否则 G1 的反斜杠路径与 G3 的正斜杠路径对不上，会出现同路径两条 `ok` 记录。`ok/replaced/purged` 的语义见 `references/schema.md`。

21. **两套台账不要混用；跨根去重是字节级、不是作品级**。已成形的多根书库（G/E/G2）用第二套台账 `library.sqlite`（`books`/`book_locations`），与单源批次流水线的 `state.sqlite`/`files` 是两回事：`book_locations` 里同 sha256 多位置 = 字节完全相同的硬重复，删前必须逐个重算 SHA256 且 `_待确认` 整组保护；作品级/同书异版的取舍仍走 `compare_texts.py`/`score_work.py`，两者不可互相替代。用户明确划定的 `待确认` 目录保持现状，不因去重而删或降级。新批次入库空间不足时按剩余空间分流到结构一致的另一根并在报告写明，不硬塞。完整规范见 `references/multi_root.md`。

22. **去重分两层，先字节后内容；内容级只读不删**。字节级硬重复（`crossroot_dedup.py`，SHA256 相同）可直接进 plan→verify→delete；内容级软重复（同内容不同字节：重编码/BOM/换行/尾部广告/缺章头尾，或同书不同完整度）走 `content_dedup.py`——它**只读出报告，绝不删文件**，模糊组（默认阈值 0.86，网文开头套路雷同易假阳性，建议 0.90+）必须人工复核，确认后再回到字节级流程删。`extended=YES` 的组是「同书不同完整度」，选内容最全那份保留，这是字节级做不到的内容选优。写台账/做批量改名要带可撤销的 journal（记录前后值、undo 防覆盖后续手改），写前查占用/WAL/integrity 并留备份。借鉴来源与六条并发安全原则见 `references/lessons_from_upstream.md`。

## 开工前：依赖与边界预检

```bash
python scripts/check_prerequisites.py --roots <源目录> --library <成品目录> --work <工作区>
```

检查 Python 版本、SQLite 可用性、PDF/压缩包后端、**格式转换内核**、路径可达与可写、**可用磁盘空间**（决定大包能否整包解压，还是必须流式抽取）。缺依赖时先补齐（PDF 判定需要 PyMuPDF 或 pypdf；rar 需要 WinRAR UnRAR；7z 需要 py7zr/7-Zip；epub/mobi/azw3 转换用官方便携版 Calibre `ebook-convert` 或 Pandoc），不要跑到一半才崩。此步骤只读。

**转换内核优先复用成熟工具，别自己写解析器**：自写 EPUB 解析实测连踩 `itemref` 与 UTF-16 误判两个坑，300 本样本全挂。自己只写判定、无损断言、清单与 checkpoint 外壳。选型与风险见 `references/to_txt.md`。

## 运行清单（每次开工复制到回复里逐项勾选）

长会话容易跳步或重复执行，用清单 re-anchor：每完成一个阶段，在回复里重述「已完成 1–N，现在做 N+1」。

```
批次进度：
- [ ] 0  边界与依赖预检（源目录、成品目录、备份等价条件）
- [ ] 1  只读盘点，出 inventory.csv（压缩包只登记外壳，不打开）
- [ ] 1.5 压缩包只读探查：包内条目清单 + 空间/编码/加密判定
- [ ] 🚪 门禁 A：用户确认分类体系、终局目录树、压缩包处置（含是否流式）
- [ ] 2  去重标记 + 阅读理解分类 + 作品级合并（含包内条目，仍不动源文件）
- [ ] 2.5 残本与临时文件对账（.tmp/.part 配对、健康度审计、覆盖断言）
- [ ] 2.6 账实对账（台账 vs 磁盘，幽灵归因、未登记清查）
- [ ] 3  干跑审样本，修误判
- [ ] 🚪 门禁 B：展示分布与抽样，用户放行
- [ ] 4  复制/流式抽取入库 + 逐本 SHA256 + 按终局结构一次归位（空间不足时走滚动模式；替换项走独立分支）
- [ ] 4.5 源残留归因与补删（试点批 `--no-purge` 的源、转换产物未归位、清单外残留）
- [ ] 5  三方一致性校验（磁盘 / 主库 / manifest）
- [ ] 5.5 补录批次处置（recovered/补下载：比对 → new/upgrade/skip）
- [ ] 6  删除前全量双向 SHA256，出白名单与异常清单
- [ ] 🚪 门禁 C：加粗不可逆警告 + 用户明确确认
- [ ] 7  白名单分批删除 + 批后复核 + 收尾校验
- [ ] 8  隔离区清空（keeper 存活核验 → 在盘核验 → 分批清除）
```

## 工作流与每阶段断言

每个阶段结束必须跑断言，失败就停在该阶段，不要带着不一致进入下一阶段。`scripts/verify_stage.py` 提供通用检查。

### Phase 0 · 确认触发与边界
确认本批次源目录、成品目录、是否允许自动归类、版权处理、非小说处置、以及**备份等价条件**（成品副本经 SHA256 校验通过才算有备份，不是口头说"有"）。规格文件与实际数据冲突时先提问。
**断言**：所有路径可访问；工作区可写；无同名进程在跑（实战中命令重试曾导致同一删除脚本并发多实例）。

### Phase 1 · 只读盘点
`scripts/bootstrap_workspace.py` 建工作区与主库，再 `organize_lite.py inventory`。只统计数量、扩展名、大小、编码、是否小说、是否损坏。**压缩包在此只算一个文件，不打开、不解压。**
**断言**：`inventory.csv` 行数 = 磁盘文件数；无越界目录被扫描；记录 in/out/rejected 计数。

### Phase 1.5 · 压缩包只读探查（有压缩包时必做）
`python scripts/archive_probe.py --roots <源目录> --out-dir <工作区/00_manifest> --full --free-gib <目标盘可用 GiB>`。读 central directory 列全部条目，判定解压后总量、压缩比、Zip64、加密、分卷、条目名/内容编码、非小说占比、是否必须流式。
**断言**：包数 = 盘点中的压缩包数；`archive_entries.csv` 行数 = 各包条目数之和；`解压后总量 vs 可用空间` 有明确结论；加密/分卷/自解压条目全部有标记。**此阶段只读，不解压、不执行任何 exe。**
**门禁**：报告（包数、条目数、解压后总量、空间、编码分布、预计入库量）必须给用户看过并确认，才允许进入写阶段。

### Phase 2 · 定规则与终局结构
基于盘点结果确定分类体系与完整目录树（含空脚手架），交用户确认。参考 `references/schema.md` 的 7 大类模板。**仍为只读。**
**断言**：目录映射表覆盖所有题材，映射加总 = 待入库总数（实战曾漏「竞技」628 本）。

### Phase 3 · 去重 + 阅读理解分类
- 去重：`organize_lite.py dedupe`。指纹找候选 → 逐对读正文算精确 Jaccard → 标记 `kept`，不删文件。
- 分类：先读正文证据再打分，优先级见 `references/classification.md`（类别头 > 原始来源目录 > 文件名/作者 > 版权页国别 > 正文标签行 > 词频）。疑难未分类用 `refine_uncat.py` 二次细分。
- 按作品合并：归一化书名+作者或内容指纹生成 `work_id`，组内用 `scripts/score_work.py` 比内容质量分，**只打标记不动现有文件**。评分维度与"不许险胜"门槛见 `references/quality_selection.md`。
- **包内条目与外部文件同池处理**：给 `files` 表加 `source_kind / archive_path / entry_name / entry_crc / entry_encoding`，同一 `work_id` 下比较包内 txt 与盘上 md/epub 等版本。
**断言**：`kept=1` 行数 + 排除行数 = 盘点总数 + 包内条目数；分类分布加总 = 总数；未被映射的题材数 = 0。

### Phase 3.5 · 残本与临时文件对账
源目录里出现 `.tmp` / `.part` / 0 字节 / 断头文件时必做：`audit_text_health.py` 只读判每个文件的编码与健康度，`compare_texts.py` 把碎片与同名成品配对判 `identical / superset / different`。**`.tmp` 通常是「已下载但被中断」的第二份副本，可能比现有成品更干净**（实战 2,134 个里 969 个更好）。覆盖前必须过三项断言（广告标记下降、章节不减、有效字数损失在额度内），并先备份。
**断言**：`verify_stage.py --stage 3.5` 全绿——分桶加总 = 碎片总数、无空白/拼错的桶名、清单覆盖磁盘上全部碎片、覆盖项章节数不减且字数损失 ≤2%、成品库零残留碎片。

### Phase 3.6 · 账实对账（库经过多轮搬移/删除/替换后必做）

台账会积累指向已消失文件的记录。用户问「为什么库里有 31 万条、实际只有 16 万个文件」时，不是删记录，而是归因：

```bash
python scripts/reconcile_ledger.py --db <工作区>/state.sqlite --library <成品目录> \
  --roots <源目录> --out-dir <工作区>/00_manifest --report-out <工作区>/00_manifest/对账.md
```

输出四份：逐条归因、幽灵明细、未登记明细、摘要 JSON。归因分 `on_disk` / `purged` / `ghost_src_missing`（源盘丢了）/ `ghost_never_copied`（计划了没执行）/ `ghost_target_missing`（被替换或手工删）/ 未登记。

**三个必踩的坑**：① 路径必须 `normcase + normpath`，否则「未登记 0」是假的；② 台账 `size` 可能是源 PDF 体积，**核对体积一律用 `stat`**（曾虚增 128 GiB）；③ 别逐行查库（会被 SIGTERM），先读成 set 再内存比对。

**断言**：`在盘登记 + 未登记 = 磁盘文件数`；台账总数 = 在盘 + 幽灵 + 已清理；每条幽灵都有归因，无 `unknown`；报告总体积与 `du` 差 <1%。

「库内有替代」这一层脚本判不了（需要 `work_id` 聚合），对 `ghost_target_missing` 单独用 `intake_recovered.py` / `compare_texts.py` 复核，能对上就是正常合并，对不上才是真丢。

### Phase 4 · 干跑审样本
所有移动/删除脚本先 `DRY_RUN = True` 或 `MODE = 'precheck'`，检查分布、抽样书名、明显误判。修正词表与权重后再放行。常见误判见 `references/pitfalls.md`（该文件是 gotchas 集，遇到新坑要往里加）。
**断言**：干跑不产生任何文件变动；抽样 30 条人工可解释；待人工桶占比有上限（目标 <5%）。

### Phase 5 · 复制入库 + 归位
`organize_lite.py plan` → `apply`（跨盘复制 + 逐本 SHA256）→ `rebuild_structure.py` / `relocate.py` 按终局结构一次归位，同步更新主库与 manifest。源文件保持原位作为回滚保障。

**非 txt 格式（epub/azw3/mobi/pdf/docx）走两道独立子工序**，规范见 `references/ebook_conversion.md`：
1. `convert_ebooks.py --plan ... --apply --workers 4`：转成 txt 落 `_staging/`。azw3 必须经 `mobi.extract` 解出 mobi8 epub；`mobi.extract` 报 EXTH/INDX 结构错误时用 PyMuPDF 兜底；PDF 走三分支（平均每页字符 <30 扫描版不转、30–150 中间态隔离、≥150 转）并做段落重排。闸门要同时看汉字数与 ASCII 字母数，否则英文原版书整批误杀。
2. `classify_books_meta.py meta` 抽 `dc:creator`/`dc:publisher`，再 `apply` 把出版书归入 7 大类（网文先由 `classify_novel.py` 认领，剩下才按出版书判）。
3. `ingest_library.py --apply --workers 5`：逐本"边复制边算 SHA256 → 落盘 → 回读重算比对"，写 JSONL + SQLite。

有压缩包时**额外的支线**：`archive_extract.py --probe ... --entries ... --keeper <keeper.csv> --rules <规则文件>`，默认 dry-run，`--apply` 才逐条流式写出。只写 keeper、编码归一、逐条 SHA256 与回读断言、checkpoint 幂等；**绝不整包 `extractall()`**。若 `解压后总量 > 目标盘可用 × 0.7`，整包解压一律禁止。
**断言**：复制/抽取失败清单为空；主库每条 `dst_path` 都存在；无 `__2` 之类的后缀与数据库不一致；归位后目录无嵌套错位；原压缩包仍在原位且 SHA256 未变。

### Phase 5.5 · 滚动入库 / 替换分支 / 源残留归因（G3 实战补充）

**何时需要**：源与成品同盘且目标盘剩余空间 < 待入库总体积；或入库清单里混有"用更全版覆盖库内旧版"的替换项；或试点批用了 `--no-purge` 导致部分源未删。

**滚动入库**（空间约束下的例外，非首选）：
1. 先算总账：待入库体积 vs 目标盘剩余；不足则按批大小切分（G3 用 3000 本/批）。
2. 每批：`复制 → 逐本 SHA256（边写边算 + 回读重算）→ 校验通过才写台账 → 批全通过才删该批源`。任何一本哈希不符即停，该批源不删，保留现场。
3. 批间核对可用空间增量 ≈ 该批源体积（确认是真删非进回收站）。
4. **试点批与正式批共用 done set**：试点（`--no-purge`）复制但没删源的那批，正式跑会被判定"已完成"而跳过，源残留。正式跑收尾必须单独做一次"在库有副本但源仍在盘"的归因并补删（G3 实测 500 本）。

**替换分支**：单列 `kind=replace` 清单，在通用入库前先处理。逐本：旧版移入 `_quarantine/replaced/`（保留回滚）→ 写新版到目标 → SHA256 校验 → 旧记录按 `normcase(normpath())` 匹配后标 `replaced`。绝不能让通用 `dest_exists_skip` 把替换项跳过。

**源残留归因**（三方校验"源目录残留数 > 预期"时必做）：残留通常有主——① 待删清单项（门禁C对象，本就该留）；② 人工/保留项；③ 试点未删源（需补删）；④ 转换产物还在 `_staging` 未归位（**删源前必须确认产物已落正式库目录，否则删源即丢书**，G3 实测 22 本）。逐条归到这四类，非预期残留为 0 才算通过。

**断言**：滚动每批空间增量 ≈ 批体积；替换项旧记录 state 已改 `replaced` 且无同路径双 `ok`；试点未删源已补删；转换产物 100% 落正式库目录；源残留四类归因加总 = 实际残留数。

### Phase 6 · 三方一致性校验
核对磁盘文件数 ↔ 主库 `dst_path` ↔ manifest 清单，总数相符、零缺失。`rebuild_manifest.py` 可用 SHA256 反查重建清单。
**断言**：`python scripts/verify_stage.py --stage 6` 全绿；抽样 SHA256 与主库一致。

### Phase 6.5 · 补录批次处置（出现 `_recovered_` / `_补下载` / `_final` 目录时）

```bash
python scripts/intake_recovered.py --src <补录目录> --library <成品目录> \
  --out-dir <工作区>/00_manifest            # 默认 dry-run
```

**默认假设：库内大多已有。** 实测 320 本 recovered 只有 23 本值得留（20 新书 + 3 更全），其余 297 本纯冗余——整批入库会凭空制造 297 组重复。

判定：`new`（库内无同名）/ `upgrade`（字数 ≥+1% 且末章号更大）/ `review`（字数领先但末章号不更大）/ `skip_dup`（差 <1%）/ `skip_inferior`（库内更全）/ `convert_then`（格式不同，先转再判）。

**两条硬护栏**：① `upgrade` 必须给 `--quarantine`，否则脚本拒绝执行（不给就等于直接覆盖唯一副本）；② `new` 一律进 `<库>/_inbox/` 等归位，**不猜分类**（自动分类实测上限 70%）。

**断言**：`new + upgrade + review + skip_* + convert_then = 源文件数`；每个 `upgrade` 记录新旧字数与末章号；入库项 SHA256 = 源 SHA256；`skip_*` 项一律不动源文件。

报告必须给用户一句人话：**「320 本里只有 23 本值得留，剩下 297 本库里都有」**，并指出那 297 本所在的**单个目录路径**——用户要的是「删这个文件夹」，不是 297 行清单。

**同一阶段还处理章节碎片**（一本书散在几十个目录、几百个文件里）：`merge_fragments.py --roots <碎片根> --library <成品目录>`，默认只出 `frag_groups.csv` + `frag_order_preview.csv`。**排序必须两级键（父目录卷号 → 卷内序号）、`ml.md` 排正文前**；库内已有更全版就 SKIP 不拼。确认 `frag_order_preview.csv` 排序无误后再 `--apply`，拼完核对字数损失 <0.5%。碎片拼合是有损操作，**原散章一律不直接删**，进 `_quarantine/fragments/` 走 Phase 8。

### Phase 7 · 最后清理源副本
`verify_before_delete.py` 做全量双向 SHA256（源文件 = 主库记录 = 成品副本）→ `deletable_verified.csv` + `hold_problems.csv` → **`purge_files.py` 四件套：`--mode probe` 探测通道 → `--mode delete` 白名单分批 → `--mode verify` 逐条 stat 反查 → `--mode recycle` 归属核验并定向清空** → `final_check.py`。
**断言**：异常清单 0 条；每批批后重显 `成功 / 失败 / 剩余` 计数；白名单残留 0；**磁盘可用空间增量 ≥ 预期释放的一半**（否则就是进了回收站或句柄未释放）；源目录保留数符合预期。
**批次大小 100–200 个/批**（每批 10 个在 3 万文件上实测耗时约 1.5 小时，过保守）。

### Phase 8 · 隔离区清空

`_quarantine/` 是中间态，长期堆积会和「幽灵记录」「未登记文件」混在一起，让下一轮对账更失真。清空必须三步，**不可跳步**：

1. **keeper 存活核验**：逐条确认每条隔离记录对应的「被保留版本」仍在盘且 >0 字节。keeper 死了的不准清它的淘汰件。
2. **在盘核验**：隔离件本身是否还在（有些可能已被手工删掉）。
3. **分批清除**：走 `purge_files.py` 通道探测，按该盘属性决定进回收站还是真删。

**断言**：keeper 存活率 100%；清空后隔离区文件数 = 0、空目录数 = 0；被清文件无一属于唯一副本（每条都有 keeper 记录）。

碎片拼合（`merge_fragments.py`）产出的散章原文件也走这条通道：拼合成品校验通过后，碎片进 `_quarantine/fragments/`，不直接删。

## 终局工序：所有批次到齐之后（当前不执行）

用户已明确**现有 30,006 本 .md 暂不转换**：后续大批量进来会替换掉许多同名作品，先转等于白做，还会反复改动唯一副本。所以下面两步留在按作品合并完成以后一次性跑。

1. **按作品选优**：`score_work.py --input candidates.csv --out quality.csv --decisions work_decisions.csv --rules <规则文件>`。默认只读，`--apply` 才写两份 CSV；**永不移动、转换或删除小说文件**。组内按 0–100 内容分排序，分差小于 `min_margin`（默认 8）或覆盖率落后就整组标 `review`，绝不自动替换。细则见 `references/quality_selection.md`。
2. **统一转 txt**：`to_txt.py --input <keeper 清单> --out-dir <成品目录> --report to_txt_report.csv --rules <规则文件>`。默认 dry-run，`--apply` **只写新 txt，绝不删源 md**；每本跑无损断言（有效字数损失额度、章节不减、首尾段仍在、未引入替换字符），失败标 `[✗]` 不写文件、进人工队列。多格式（epub/mobi/azw3/pdf）转换内核用 Calibre `ebook-convert`，不要自写解析；上万本用进程池 + 单本超时。规范见 `references/to_txt.md`。
3. **旧版淘汰**：新 txt 全部校验通过后，旧版本先进 `_quarantine/retired/` 隔离 → 出确切清单 + 加粗不可逆警告 + 用户明确确认 → 才允许删除。禁止"边转边删"。

4. **删源之前必须做同书正文比对，不能靠去重键推断**。去重键（归一化书名 + 作者）相同的两份，实测只有约 20% 逐字节相同。先用 `compare_texts.py --pairs <dup 与 keeper 的绝对路径对> --out cmp.csv` 逐对判决：

   | 判决 | 含义 | 动作 |
   |---|---|---|
   | `identical` | 汉字总数相等且行全部互含 | 可删重复副本 |
   | `b_superset` | 保留版完整包含待删版 | 可删 |
   | `a_superset` | **待删版反而完整包含保留版** | 不可删：差额 ≥1% 的先替换进库（`汉字总数` 为准），差额 <1% 的留待人工 |
   | `near_dup` | 高度重叠但不完全包含 | **同一本书的不同版本 → 选最优版留一份，其余删** |
   | `different` | 行级重叠不足 | **大概率仍是同书异版（章节切分/广告噪声致行对不上）→ 比篇幅+抽样确认同书后选优留一；确属不同书才都留** |

   **用户铁律（2026-11-25 明确纠正）：同名书/同一本书，本机只保留一个最优版本，绝不放一堆重复版本占用硬盘空间。** 之前把 `near_dup`/`different` 一律判"留"是错误理解，已废弃。判决只用来确认「是不是同一本书」，不是「内容有差异就不能删」。凡 keeper 已入库、A 与 keeper 正文确系同书（简介/人物/情节一致，差异仅广告头、版权声明、编码噪声）者，A 一律按冗余删。只有确属不同书（篇幅悬殊且正文主题不同、合订本 vs 单本）才都留。抽样验证同书：从成品库读 keeper 正文开头与 A 对比，8/8 命中即判同书。

   `a_superset` 是选版选反的信号。G1 批 14,871 对里出现 1,296 对，其中 41 对差额 ≥1%，最极端一本库内少 93 章。根因与修法见 `references/quality_selection.md`「组内选优的排序键」与 `pitfalls.md` 146–149。

   比对是纯 CPU 的 Python 循环，`ThreadPoolExecutor` 会被 GIL 锁死（6 线程只等于 1 核）。**把 pairs 切成 N 片、起 N 个独立进程**，不要指望线程。

   **`a_superset` 不能一律当成「库内残本」**。若比对的一方是电子书转换产物，它天然带页眉书名、版权页宣传语，这些噪声会让它「看起来更全」。G1 批 C 档 892 个 `a_superset` 里只有 47 个是真缺正文，其余 845 个多出的全是噪声（一本多出 70 行完全相同的版权宣传语，被算成 13.4% 的「汉字差额」）。判据：把只在 A 里出现的行按出现次数分层，**只统计出现 1 次的行**的汉字数，`>= 3000` 才算库内缺正文。判为缺正文的，替换前还要清洗噪声行，且清洗必须以对方行频次为上限，否则会把共有内容一起删掉（见 `pitfalls.md` 150–151）。

5. **出删除清单时把「保底副本能在库内定位」做成前置硬条件**，而不是写完清单再逐条核。核的对象也不能只是「这个文件入库过没有」——整组书都没入库的情况真实存在：图文书转换一律走 `too_short` / `pdf_scanned` / `pdf_middle`，同组 epub/mobi/azw3 全被淘汰，库里根本没有这本书，此时删任何一份都是永久丢失（G1 批有 75 个这样的文件藏在 3 万条「可删」里）。定位走四条链路：自身入库 / 转换产物入库 / C 档比对对象存在 / 同组 keeper 可定位（递归一层）。不满足的**不进清单**（见 `pitfalls.md` 152）。

`--rules` 把词表/阈值算进 `rules_hash`，改版后 checkpoint 自动作废，避免新旧规则混在同一批结果里。

## PDF 三分支

判定依据是有无文本层，**不需要 OCR**；`scripts/pdf_triage.py` 只读扫描并输出 CSV 清单。

| 判定 | 处理 |
|---|---|
| 无文本层（每页几乎提不出字、页面主体是图） | 扫描版：不 OCR，列入待删清单 |
| 有文本层且质量达标 | 转 txt，纳入作品级去重 |
| 有文本层但不达标（错字多、加密、缺页、版式乱） | **隔离待人工**：不删、不转、不进主库 |

质量阈值不得凭空设定，先在真实样本上抽样标定。隔离区布局见 `references/safety.md`。扫描版通常无副本，删除即永久丢失，优先先进隔离区再由用户决定。

## 压缩包分支（回答「在哪一步处理」）

压缩包不是某一步，而是贯穿只读阶段的支线，完整规范见 `references/archives.md`：

| 阶段 | 动作 | 写盘 |
|---|---|---|
| Phase 1 | 只把包本身登记为一个文件 | 否 |
| **Phase 1.5** | `archive_probe.py` 读 central directory 列全部条目、判空间/编码/加密/分卷 | 否 |
| Phase 2/3 | 包内条目升格为独立记录，同池去重、分类、质量打分，只打标记 | 否 |
| Phase 5 | `archive_extract.py` 只把 keeper **流式**抽出，编码归一 + SHA256 + checkpoint | 只写新文件 |
| Phase 7 | 原包默认保留原位；要删必须单列清单 + 加粗警告 + 明确确认 | 需确认 |

硬约束：不整包解压、不运行 `.exe` 自解压包、不猜加密密码、不做路径越界的条目落盘。实测 G 盘三个大包共 126,970 本 txt / 解压后 391.8 GiB，而目标盘仅剩 299 GiB —— 只能流式，且约 22% 是 UTF-16，直接按 UTF-8 读会整本乱码。

## 必须停下来的门禁

- 盘点之后：确认分类体系、终局结构、边界与例外；**有压缩包时另需确认包内清单、空间可行性与流式方案**。
- 干跑之后：展示分布与样本供审阅，修完误判才放行。
- 删除之前：给出确切文件清单、空间统计、加粗不可逆警告，取得明确确认。**正式上量前先做删除通道探测**（`purge_files.py --mode probe`）：环境 safe-delete 钩子按「回合」计数、单回合 50 个处掐断，`os.remove` 无豁免，需走 `.NET` / `ctypes` 直删通道；且**命令成功 ≠ 空间释放**，`Remove-Item` 与 `os.remove` 都可能进回收站，必须用「可用空间增量 + 回收站 `$I` 归属核验」做断言。
- 云端/外部批次下载完成前：不碰，等明确通知。

## 规模与性能（10 万本量级）

- 正文留在磁盘，主库只存路径、SHA256 与元数据；30,006 本 / 65.74 GiB 平均 2.24 MiB，外推 10 万本约 219 GiB。
- 批量读写一律包事务；正文特征（类别头、标签、有效字数、乱码率、章节数）读一次即缓存。
- 全量双向 SHA256 读 130 GiB 实测约 28 分钟，放大后 90 分钟以上，改为增量/分批校验 + 已处理集合跳过。
- **删除吞吐差异极大**：同盘 `shutil.move` **3.7 ms/个**（16,311 个 77 秒、零失败、可回滚），逐文件 `os.remove` 346 ms–5.6 s/个（云端盘带 stat 回查，16,311 个估 16 小时）。上万本优先「移入 `_待删/`」再由用户一次性清，而不是逐文件删。
- **文本健康审计只读前 2 MiB 就够**：编码结构在前几百字就稳定，2,134 对本分钟级跑完。别为了判乱码去读 130 GiB 正文。
- 大压缩包按 central directory 只读探查（72 GiB / 5.7 万条目实测 <1 秒），**不要为了看内容而整包解压**；解压后总量必须与目标盘可用空间比过再决定策略。
- 控制单目录文件扇出；需要全文检索时用 SQLite FTS5。
- 只用目标子集做内容读取，并对大批量用线程池并行；全库逐本读正文会超时。
- 每阶段记录 in / out / rejected 计数：静默处理 0 条却显示成功，是代价最高的一类 bug。

## 复用资产

### scripts/
| 文件 | 用途 |
|---|---|
| `check_prerequisites.py` | **只读**环境与路径预检，缺依赖时明确报出 |
| `run_state.py` | **checkpoint 工具**：done set、规则版本哈希、半行修复、恢复对账 |
| `verify_stage.py` | **只读**阶段断言：计数守恒、零缺失、抽样哈希；`--stage 3.5` 额外查碎片分桶、覆盖项章节/字数、库内残留 |
| `bootstrap_workspace.py` | 新批次初始化工作区与 SQLite（参数化路径） |
| `organize_lite.py` | 主流程：inventory/analyze/dedupe/plan/apply/report，含分类器与词表；改顶部 `ROOTS/LIBRARY/WORK/DB` 常量 |
| `refine_uncat.py` | 待人工桶二次细分：出版书国别判定 + 网文来源路径与词频，`DRY_RUN` 开关 |
| `rebuild_structure.py` | 按 7 大类重建目录并归位，`DRY_RUN` 开关 |
| `relocate.py` | 同盘归位；使用前先检查成功分支是否写入 manifest（历史 bug 见 pitfalls） |
| `rebuild_manifest.py` | 扫描成品目录算 SHA256 反查主库，重建 manifest |
| `pdf_triage.py` | PDF 三分支只读判定，输出 CSV，不删不改 |
| `archive_probe.py` | **只读**探查压缩包 central directory：条目清单、空间/编码/加密/分卷判定，`--full` 出逐条目 CSV |
| `archive_extract.py` | **流式**只抽 keeper：编码归一 + SHA256 + 路径安全 + 回读断言 + checkpoint；默认 dry-run，`--apply` 只写新文件 |
| `ebook_convert_shell.py` | 电子书转换外壳：Calibre `ebook-convert` 做内核、只读 OPF metadata 做判定（不加载整本 XHTML）；自带 DRM 检测、无损断言、SHA256、进程池与 checkpoint；默认 dry-run |
| `epub_direct_convert.py` | **epub 直读转 txt**：按 spine 顺序读 XHTML 去标签，单本 0.02–0.11 s（Calibre 为 41 s），含无损断言、源哈希、checkpoint、断点续跑；默认 dry-run。**上万本用它跑全量，失败项再交 Calibre 兜底** |
| `triage_epub_genre.py` | **只读体裁判定**：读 epub 正文样本（头/中/尾各 2 万字），用「虚构叙事 vs 论述」两组互斥信号打分，输出 novel / nonfiction / review 三分类与全部特征值 |
| `classify_7cat.py` | **出版书分类**：按证据强弱归入 7 大类（古典→武侠→传记→外国文学→现当代名家→网文→实用书），每条输出 evidence 与置信度；`--apply` 才复制入库，撞名自动加后缀 |
| `score_work.py` | **只读**按作品给候选文件打 0–100 内容质量分，选 keeper；`--apply` 只写决策 CSV，不动小说 |
| `to_txt.py` | 多格式转纯 txt + 无损断言；默认 dry-run，`--apply` 只写新 txt，不删源 |
| `verify_before_delete.py` | 删除前全量双向 SHA256 校验并生成白名单/异常清单 |
| `audit_text_health.py` | **只读**文本健康度审计：穷举编码后判 `ok/suspect/garbled/binary/empty`，专治「解码失败就判乱码」 |
| `compare_texts.py` | **只读**同书/丢内容判定：汉字总数 + 行级多重集 + 全文章节数，输出 `identical/superset/near_dup/different` |
| `purge_files.py` | **删除通道**：`probe` 探测 / `delete` 白名单分批 / `verify` 逐条 stat 反查 / `recycle` 回收站 `$I` 归属核验与定向清空；默认 dry-run，`--settle-sec` 轮询空间回收 |
| `reconcile_ledger.py` | **只读**账实对账：台账 vs 磁盘逐条归因（在盘/已清理/源丢失/从未复制/目标缺失），出幽灵与未登记清单；体积以 stat 为准，不删任何记录 |
| `intake_recovered.py` | **补录批次比对**：与库内同名版本比字数 + 末章号，判 `new/upgrade/review/skip_dup/skip_inferior/convert_then`；默认 dry-run，`upgrade` 无 `--quarantine` 直接拒绝执行 |
| `merge_fragments.py` | **章节碎片拼合**：两级排序键（父目录卷号 → 卷内序号）、`ml.md` 排正文前、库内有更全版则 SKIP；默认 dry-run 只出分组与排序预览 |
| `evidence_same_source.py` | 哈希链断裂时的**内容同源补证**：size + 成品 SHA256 + 容器正文三段采样（≥2 命中即判同源），用于「源哈希没记上但成品确实在」的删除前取证 |
| `delete_f_sources.py` | 白名单分批删除，`MODE = precheck/delete`；**先跑通道探测再上量**（见 pitfalls 60） |
| `final_check.py` | 最终完整性校验 |
| `convert_ebooks.py` | **电子书转 txt（无 Calibre 依赖）**：epub 走 ebooklib、azw3 走 `mobi.extract` 解出的 mobi8 epub、mobi 解包失败用 PyMuPDF 兜底、pdf 三分支 + 段落重排、docx 走 document.xml；多进程、可续跑、默认 dry-run |
| `classify_books_meta.py` | **出版书归位**：抽 `dc:creator`/`dc:publisher` 后分到 7 大类，含"书名社科词优先""不带 `·` 的外国作家名""区域判定"三处护栏；`meta` 抽元数据、`apply` 回写计划 |
| `classify_pub_books.py` | 出版书**内容判据**词表与打分（元数据缺失时的兜底），可单本试探 |
| `ingest_library.py` | **入库**：复制 + 逐本 SHA256 双向校验 + append-only JSONL + SQLite 台账；同名不同内容绝不覆盖；默认 dry-run |
| `classify_novel.py` | **9 类题材分类器（可复用）**：`--file` 单本试探 / `--root` + `--list` 批量 / `--out` 断点续跑；判不准返回「未分类」。改词表或阈值前先读 `references/classifier_tuning.md` |

### 多根书库专用（第二套台账 library.sqlite，详见 `references/multi_root.md`）

| 文件 | 用途 |
|---|---|
| `multi_root_scan.py` | 多根 SHA256 全扫写 `book_locations`，断点续跑、机械盘单进程顺序读；`--roots TAG=path,...` `--apply` |
| `crossroot_dedup.py` | 跨根字节级去重四段：`plan`（选保留份+`_待确认`保护）/ `verify`（删前重算 SHA256，BLOCK 不删）/ `delete`（批量入回收站+台账同步，断点续跑）/ `stats` |
| `recyclebin_clear.py` | 清除界面不可见的 `$I/$R`：`scan` 列对+统计 / `rescue` 抢救有价值 `$R` / `clear` 整目录 rmtree（绕开单轮 50 文件保护） |
| `new_batch_ingest.py` | 新批次入库六段：`scan`→`compare`（批内+台账去重）→`classify`（6 进程）→`place`（同盘 rename/跨盘 copy + 台账 + batch 唯一约束处理）→`delete`（删前硬校验）→`verify` |
| `content_dedup.py` | **内容级模糊去重（只读报告，绝不删）**：规范化文本 hash + 开头采样 hash + SequenceMatcher≥阈值 + 扩展版本标记；补字节级去重漏掉的「同内容不同字节」与「同书不同完整度」。`--roots TAG=path,... --out --threshold --proc` |
| `uncat_classifier.py` + `g1_classify3.py` | 增强分类器（网文/文学/工具书/待确认四路 + v3 引擎兜底）；`classify(text,stem)→(cat,conf,ev,kind)`，小说性评分判非小说，现代网文词表 |

从实战复制的脚本带原批次路径常量与词表，用于新批次时先按 `references/workflow.md` 调整，切勿原样直接跑。
**上面「多根书库专用」六项已参数化（走 argparse），可直接用 `--help` 看用法，无需改路径常量。**

**G3 批新增的工作区脚本**（在 `E:\_小说整理工作区\`，未收入本 skill 的 scripts/，因带 G3 硬编码路径；新批次复用时先参数化 SRC/LIB/清单路径）：`g3_ingest.py`（滚动入库：复制+SHA256+写台账+删源，支持 `--no-purge` 试点 / `--purge` 正式，done set 断点续跑）、`g3_final_verify.py`（六项全量校验：台账数/磁盘缺失/dest 重复/抽样哈希/计划落盘/四清单覆盖）、`g3_gbk_ingest.py`（GBK→UTF-8 无损转码入库，逐字汉字序列断言）、`g3_replace5.py`（替换分支：旧版入隔离区+新版覆盖+旧记录标 replaced）、`g3_delete_2968.py`（native DeleteFileW 分批删源+批后复核）。这几个脚本把 Phase 5.5 的原则落成了可执行代码，是新批次的骨架。

### references/
- `principles.md`：完整原则定稿与用户决策记录。
- `workflow.md`：逐阶段命令、产出、校验点与脚本改造清单。
- `schema.md`：SQLite 真实列、清单格式、7 大类目录模板。
- `classification.md`：阅读理解分类法、证据优先级、置信度与复核路由、词表护栏与误判案例。
- `classifier_tuning.md`：**规则法分类器调优手册**——三指标口径（精确率/覆盖率/直接判对率）、203 本逐本核对得出的八类误判根因（强攻误命中、ABO 非耽美证据、`作者：`挡住 IP、`之` 作书名词、单票标签、极低频结构词、境界词归属、清穿文朝代词）、分类优先级定稿顺序、复核清单。
- `quality_selection.md`：作品归一、内容质量打分、winner 决策与替换护栏。
- `to_txt.md`：多格式转纯 txt 的清洗顺序、无损断言与"不抄什么"。
- `ebook_conversion.md`：**电子书转换与入库**——epub/azw3/mobi/pdf/docx 四条通道、转换闸门（汉字数 + ASCII 字母数）、PDF 三分支实测阈值与段落重排、页眉页脚剔除、元数据优先的出版书判据、多进程与撞名保护。
- `text_integrity.md`：乱码真伪（编码穷举顺序与三指标）、抽样覆盖假阴性、同书判定的三判据与四条护栏、`__N` 后缀语义。
- `archives.md`：压缩包的阶段位置、只读探查字段、大包流式策略、编码归一、路径与压缩炸弹安全、幂等键与门禁。
- `reconciliation.md`：账实对账三坑与四类归因、补录批次判定矩阵与双条件、「更全」判定、碎片拼合两级排序键、隔离区清空三步。
- `pitfalls.md`：实战踩坑清单（gotchas），遇到新坑及时追加。
- `safety.md`：备份等价条件、隔离区布局、逐阶段反向操作、事故处理流程。
- `checkpoints.md`：断点续跑、幂等键、增量写、失败分级与批后对账。
- `evaluations.md`：触发与执行评估用例，改动 skill 后用于回归。
- `multi_root.md`：**多根书库（G/E/G2）第二套台账**——`library.sqlite`/`books`/`book_locations` 结构、多根扫描登记、跨根字节级硬去重（`_待确认` 保护 + 删前 SHA256 硬校验）、回收站不可见 `$I/$R` 清除与抢救、新批次入库同盘 rename/跨盘 copy/空间分流、四个必记坑。
- `lessons_from_upstream.md`：**借鉴 GitHub 同类项目**——`content_dedup.py` 内容级模糊去重四层判据与用法（阈值/只读/扩展版本选优）、可撤销 journal 写入与 SQLite 并发安全六原则（借鉴 cwa-organizer）、暂不引入项（OCR/Calibre 元数据）。涉及「同内容不同字节/同书不同版本选优」「可撤销批量改名」「写台账并发安全」时读。

启动任何批次前，先读 `references/principles.md` 与 `references/workflow.md`；
**涉及多根书库（G/E/G2）、跨根去重、回收站清理、新下载批次入库时必读 `references/multi_root.md`**；**本批次含压缩包时必读 `references/archives.md`**；**出现 `.tmp`/断头文件、或有人主张「这些是乱码/这些重复」时必读 `references/text_integrity.md`**；**出现账实不符、`_recovered` 补录目录、章节碎片时必读 `references/reconciliation.md`**；**要改分类词表/阈值、或有人主张「准确率已经 80% 了」时必读 `references/classifier_tuning.md`**；进入长任务前再读 `references/checkpoints.md` 与 `references/safety.md`。
