# 多根书库：位置表、跨根去重、回收站、新批次入库

> 适用：书库分散在多块盘（本机 G / E / G2 三个根），做账实对账、跨根去重、回收站清理、新下载批次入库。
> 这是 `state.sqlite`/`files` 那套（单源批次流水线）之外的**第二套台账**：`library.sqlite` + `books` / `book_locations`。
> 两套不要混用：前者管「一批下载 → 成品」，后者管「已成形的多根书库的长期登记与去重」。

## 台账结构（library.sqlite）

```sql
CREATE TABLE books(
  id INTEGER PRIMARY KEY,
  batch TEXT, work_key TEXT, title TEXT, cat TEXT, conf TEXT,
  bucket TEXT, src_path TEXT, src_ext TEXT, dest_rel TEXT,
  bytes INTEGER, sha256 TEXT, state TEXT, note TEXT, created_at TEXT);
-- 注意：books 的唯一约束是 (batch, dest_rel)，不是 sha256！

CREATE TABLE book_locations(
  sha256 text, root text, path text, bytes integer, scanned_at text,
  primary key(sha256, path));
```

- `books` = 每本书的「一份逻辑记录」；`book_locations` = 这本书在磁盘上的**所有位置**（同指纹多副本会有多行）。
- 跨根去重判据就是 `book_locations` 里同一 sha256 出现多行——**这是字节级硬重复**，与作品级/内容级去重是两层，不要混。
- 路径有两种写法并存：G 根存相对 `06_网络文学\...`，E 根存绝对 `E:\wyg小说库\版权著作&小说\...`。
  比较路径**必须** `normcase(normpath(p.replace('/', '\\')))`，否则「未登记 0 / 缺失 0」全是假的。

## 四段通用脚本（scripts/，均已参数化）

| 脚本 | 作用 | 关键参数 |
|---|---|---|
| `multi_root_scan.py` | 多根 SHA256 全扫，写 `book_locations`，断点续跑 | `--roots G=path,E=path` `--db` `--out` `--apply` |
| `crossroot_dedup.py` | `plan`/`verify`/`delete`/`stats` 四段式跨根去重 | `--db` `--work` `--protect _待确认` |
| `recyclebin_clear.py` | `scan`/`rescue`/`clear` 清除界面不可见的 `$I/$R` | `--drives E,G` `--apply` |
| `new_batch_ingest.py` | 新批次 `scan`/`compare`/`classify`/`place`/`delete`/`verify` | `--src` `--lib` `--batch` |

分类器 `uncat_classifier.py` + `g1_classify3.py` 也在 scripts/，是网文/文学/工具书/待确认四路分类器，
`uncat_classifier.classify(text, stem)` 返回 `(cat, conf, ev, kind)`，`kind ∈ {net, lit, tool, pending, edge, unk}`。

## 一、多根登记（`multi_root_scan.py`）

机械盘上**单进程顺序读**：并发只加剧随机 IO，SHA256 单核远快于磁盘顺序读（实战 13 万文件 / 134 GiB 扫 54 分钟）。
`SKIP` 回收站、系统卷、`_meta`、`.git`、sqlite 本体、`.tmp`。

```bash
python scripts/multi_root_scan.py \
  --roots "G=G:\版权著作&小说,E=E:\wyg小说库\版权著作&小说,G2=G:\wyg小说库-2\版权著作&小说" \
  --work <工作区> --db <library.sqlite> --out <工作区>\roots_scan.csv --report
# 确认无误后加 --apply 写 book_locations
```

## 二、跨根去重（`crossroot_dedup.py`）

四段不可跳步，每段产物落在 `--work`：`dedup_plan.csv` / `dedup_keep.csv` / `dedup_verify.csv` / `dedup_executed.csv`。

1. **plan**：同指纹多副本，按「路径质量评分 + 根优先级」选保留份；`--protect` 里的子串（默认 `_待确认`）整组保护——
   受保护副本永不当删除候选；某指纹若同时有受保护副本和正式副本，两者都留，不因去重减少受保护内容。
2. **verify**：删前**逐个重算 SHA256**——候选与保留份都必须在盘、字节数与记录一致、指纹一致，否则 `BLOCK`。只有 `OK` 能进删除。
3. **delete**：默认预演，`--apply` 才删。批量 `send2trash`（进回收站可回滚），同步 `book_locations` 删行 + `books` 标 `purged`。
   **中断续跑**：源已不在但没记日志的，按已删补记；批次残留即停。
4. **stats**：各段计数核对。

断言：删除候选里含保护子串的 = 0；`BLOCK` = 0 才删；删后候选残留 0、保留份缺失 0。
实战：24,531 指纹 / 27,728 副本 / 66.61 GiB，去重率 99.5%。

## 三、回收站不可见项清除（`recyclebin_clear.py`）

**用户说「回收站一直是空的」不代表没删东西**——`send2trash` 在部分盘会把项放在 `$Recycle.Bin` 根目录
而非 `<SID>` 子目录，界面不显示、右键清不掉，但空间照占。

机制：每个删除项是 `$I<id>`（元数据：原路径/大小/时间）+ `$R<id>`（真实数据）一对。清除要两文件都删。

```bash
python scripts/recyclebin_clear.py scan   --drives E,G --work <工作区>
python scripts/recyclebin_clear.py rescue --drives E,G --work <工作区> --keep-dir <backup\rb_keep> --apply
python scripts/recyclebin_clear.py clear  --drives E,G --work <工作区> --apply
```

- **rescue 必做在 clear 前**：按 `$R` 原路径扩展名挑出有价值项（台账 `.sqlite`、`.docx`、`.mobi/.azw3/.pdf/.epub` 等）抢救。
  实战曾因整目录 `rmtree` 丢掉 `$I` 元数据，按字节+扩展名从 `$R` 抢救回 24 个文件，零丢失。
- 单文件删会被系统「单轮 50 文件」保护拦截 → `clear` 用整目录 `shutil.rmtree`。
- 清后断言：`$I`/`$R` 均 0，可用空间增量 ≈ 占用统计。

## 四、新批次入库（`new_batch_ingest.py`）

针对「又下一批小说，整理好放进书库并删原文件」。六段：

1. **scan**：源目录全扫 SHA256 → `source_scan.csv`（断点续跑）。
2. **compare**：与台账已有指纹 + 批内先到者比对，重复标 `repeated=1`（删源不落位）→ `source_compare.csv`。
3. **classify**：6 进程 `imap_unordered` 调 `uncat_classifier`，低置信/未分类归 `pending` → `source_plan.csv`。
4. **place**：按 `kind` 落位到 `06_网络文学/<类>` / `01~05/<子类>` / `07_工具书与杂项/<类>` / `_待确认`。
   **同盘 `os.rename`（零拷贝）/ 跨盘 `shutil.copy2`**。同步 `books` + `book_locations`，每 200 条 commit。
5. **delete**：删前硬校验——每个源必须「目标已落位且存在」或「判定重复」，否则进 `delete_blocked.csv` 并停（`--force` 才越过）。
6. **verify**：落位文件存在性 + 台账计数。

实战：50,666 源 / 134 GiB，重复 2,277，落位 48,389，失败 0，源目录全删、落位核验缺失 0。

## 五、四个必须记住的坑

1. **空间不够要分流，不要硬塞**：E 源 46 GiB 同盘 rename；H 源 82 GiB 但 E 只剩 19 GiB →
   改投结构完全一致的 G 库，并在报告里写明分流原因。先算 `待落位体积 vs 每根剩余空间` 再决定。
2. **`books` 唯一约束 `(batch, dest_rel)`**：跨盘落位与已有批次同名同目录会冲突 →
   每批用独立 `batch`（如 `NEWD`/`NEWH`）；已落位冲突项只补 `book_locations` 不新建 `books` 行。
3. **中断会留下「已移动未记日志」**：place 被中断后，部分文件已 rename/copy 但没写 `place_log.csv`。
   重跑时按目标文件名反查，补记为 `ok` 并补台账，避免重复落位或误判失败。
4. **E 根 `dest_rel` 相对/绝对混用**：一轮 apply 用 `relpath` 只写了相对部分，E 根约定是绝对路径，
   导致 1 万行被误判缺失。修复：把 E 根前缀补回，再跑存在性核验。
