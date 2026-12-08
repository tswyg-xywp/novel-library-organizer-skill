# 借鉴同类开源项目：取长补短（2026-12-08）

> 调研 GitHub 上小说/电子书整理类项目，对标本 skill，沉淀可借鉴的能力与原则。
> 结论：本 skill 在**字节级去重、多根台账、删前硬校验、机械盘适配**上已属领先；
> 差距在**内容级模糊去重**和**可撤销 journal 写入模型**，已补前者、文档化后者。

## 调研到的项目（按相关度）

| 项目 | star | 亮点 | 与本 skill 关系 |
|---|---|---|---|
| `timckluo/ebook-scanner` | 0 | 内容级模糊去重（content-hash/ISBN/SequenceMatcher≥0.85/扩展版本）、OCR 兜底、Calibre 元数据 | **已借鉴** → `scripts/content_dedup.py` |
| `Dr-P-Akbari/ebook-library-organizer` | 0 | 九阶段安全流水线，每阶段 dry-run 优先、全程 journal 可回滚、只移入 `_recycle/` 隔离区不永久删 | 安全模型参考 |
| `Rangermike96/cwa-organizer` | 2 | SQLite 并发安全（副本读、写前占用检查/integrity check/WAL 检查/备份保留 20 份）、journal.jsonl 记录前后值 + `undo` 命令、冲突不猜 | **已文档化** → 下文原则 |
| `michaelkrisper/duplicate-file-finder` | 55 | size + SHA-256 两段式找重，CLI 简洁 | 与 `crossroot_dedup` 思路一致，无新增 |
| `HanaDigital/NovelScraper` | 111 | 下载管理 + 库，TS | 偏下载器，非本地整理，不借鉴 |

（搜索「小说整理/去重」会混入大量无关甚至政治宣传仓库，检索时按 star 与 description 严格过滤，只看真正的电子书整理工具。）

## 一、已补：内容级模糊去重 `scripts/content_dedup.py`

### 为什么需要
本 skill 原有 `crossroot_dedup.py` 是**字节级**去重（SHA256 完全相同才算重复）。
但同一本书常因「重新编码/BOM/换行差异/书名行微调/尾部广告/缺章头尾」导致字节不同、内容相同，
字节级会漏判。实战中账实核对就发现过 121 个「同名但 SHA256 不同」的版本——正是这类。

### 判据（四层，从强到弱）
1. `norm_hash` 完全相同：规范化（NFKC 全半角统一 + 去所有空白与 Unicode 标点/符号 + 小写）后一致 → HIGH
2. `head_hash`：开头采样规范化后一致 → 中置信
3. `SequenceMatcher ≥ threshold`（默认 0.86，分桶内比对避免 O(n²)）→ LOW，必须人工复核
4. `extended`：同组某份明显更长（>1.15× 且差 >20KB）→ 标记「扩展版本」，供内容选优

### 用法（只读，绝不删文件）
```bash
python scripts/content_dedup.py \
  --roots "E=E:\wyg小说库,G=G:\版权著作&小说" \
  --out <工作区>\content_dup_groups.csv \
  --sample 3000 --threshold 0.90 --proc 4
```
- 机械盘上 `--proc` 别超过 4：实测单类目 9,408 文件耗时 4.5 分钟，开太大反而随机 IO 抖动。
- **阈值要调高**：0.86 冒烟测试命中 696 个 fuzzy（网文开头套路雷同，假阳性多），建议 0.90~0.95 并人工复核；
  `norm_head_exact` 的 HIGH 组可直接采信。
- `extended=YES` 的组 = 同书不同完整度，选内容最全那份保留，这是字节级去重做不到的「内容选优」。
- 输出只是报告，**不删、不改名、不写台账**。确认后仍走 `crossroot_dedup` 的 plan→verify→delete 流程删。

### 与两层去重的关系
```
字节级（crossroot_dedup）：SHA256 相同 → 硬重复，可直接删
内容级（content_dedup）  ：字节不同但正文几乎相同 → 软重复/扩展版本，人工判定后再走硬删流程
```
两层不可混：先用字节级清掉硬重复，再对剩下的跑内容级找软重复。

## 二、文档化：可撤销写入与并发安全（借鉴 cwa-organizer）

本 skill 已有「删前硬校验 + 回收站可回滚 + 每操作 CSV 日志」，但以下原则值得在写台账/元数据时固化：

1. **写前检查**：任何写 `library.sqlite` 前，先确认无其他进程占用、无残留 `-wal`/`-journal`、
   `PRAGMA integrity_check` 通过；不通过就停。SQLite 在网络盘/多进程下锁不可靠。
2. **先备份再写**：写前存一份带时间戳的备份，保留最近 N 份（本 skill 已有 `backup/` 惯例，
   补登/去重前都应显式 `cp` 一份，见 `account_reconcile` 的 `library_before_*` 命名）。
3. **journal 记录前后值**：每个写操作不仅记「做了什么」，还要记「改前值/改后值」到 JSONL，
   使 undo 成为可能（比整库回滚更精准，尤其库内文件被移动/改名后，旧备份的路径已失效）。
4. **undo 要防止覆盖后续改动**：逐字段比对当前值是否仍等于「本次写入留下的值」，是才回滚，
   否则跳过该字段/整条，避免把用户后来手改的内容冲掉。
5. **冲突不猜**：两个候选会撞到同一目标（同名/同系列号）时，谁都不写，报 DUPLICATE/AMBIGUOUS 交人工。
6. **移动只在大小写不敏感差异时不做**：仅在大小写上不同的路径改名，在大小写不敏感的网络共享上
   可能被当成「移动」而误删文件——这类改动跳过并列人工。

> 落地状态：本 skill 的 `crossroot_dedup` 已具备 1/2/5 的雏形（verify 硬校验、备份、冲突 BLOCK）；
> 3/4/6 属于进一步增强，若将来要接管 Calibre 元数据或做「可撤销的批量改名」再实现。

## 三、可借鉴但暂不引入
- **OCR 兜底**（ebook-scanner）：图片型 PDF 用 tesseract。本库以 txt 为主，暂不需要。
- **Calibre 元数据/ISBN 抓取**（ebook-scanner / cwa-organizer）：本 skill 的分类是自研四路分类器，
  面向中文网文，比 Calibre 通用元数据更贴合；不涉及 calibre 库时不引入。
- **章节碎片合并**（ebook-library-organizer phase 3）：本 skill 已有 `references/` 里的章节拼合方案，覆盖。
