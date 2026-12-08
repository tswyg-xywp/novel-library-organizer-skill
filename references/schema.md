# 数据库、清单与目录模板

## SQLite：表 `files`（实战真实列）

数据库位置由工作区常量 `DB` 指定，默认 `state.sqlite`。主键 `id INTEGER`。

| 列 | 类型 | 说明 |
|---|---|---|
| `src_path` | TEXT | 源文件完整路径 |
| `root` | TEXT | 源根目录 |
| `rel_path` | TEXT | 相对源根目录的路径 |
| `size` / `mtime` / `ext` | INTEGER/REAL/TEXT | 文件属性 |
| `sha256` / `head_hash` | TEXT | 全文哈希 / 头部哈希 |
| `title` / `author` | TEXT | 书名、作者 |
| `source_name` / `source_path` / `source_collection` | TEXT | 原始文件名、原始完整路径（强分类线索）、原始合集 |
| `format` / `lang` | TEXT | 格式、语言 |
| `word_count` / `chapter_count` | INTEGER | 有效字数、章节数 |
| `cjk_ratio` / `garbled` / `ad_density` / `dialogue_ratio` / `quality` | REAL | 中文占比、乱码率、广告密度、对话占比、质量分 |
| `finished` | INTEGER | 是否完本 |
| `is_novel` | INTEGER | 是否小说 |
| `exclude_reason` | TEXT | 排除原因（非小说/损坏等） |
| `category` / `category_signal` / `secondary_genres` | TEXT | 主分类、判定依据、次要题材 |
| `suspected_public` | INTEGER | 疑似公版 |
| `sig` / `group_id` | TEXT/INTEGER | min-k 签名、去重组 |
| `kept` | INTEGER | 是否保留本 |
| `dst_path` | TEXT | 成品完整路径 |
| `reason` / `phase_done` / `updated_at` | TEXT/INTEGER/TEXT | 决策理由、阶段标记、更新时间 |

**重要**：表中**没有 `status` 列**。曾因 SQL 引用 `status` 导致重建 manifest 脚本失败。批量写入一律包事务，逐条 UPDATE 在 10 万行量级会显著变慢。

### 后续批次建议新增的列

`work_id`（作品主键）、`has_text_layer`、`extractable_chars`、`is_scanned`、`replace_of`、`retired_at`，以及压缩包批次专用：`source_kind`（`file` / `archive_member`）、`archive_path`、`entry_name`（还原编码后的条目名）、`entry_crc`、`entry_encoding`（条目名编码 + 内容编码）。注意 `quality`、`format`、`garbled`、`word_count`、`chapter_count` **已存在**，不要重复新建；扩展用 `ALTER TABLE ... ADD COLUMN`，先备份数据库。

**账实对账专用列**（`reconcile_ledger.py` 会用到，没有则自动跳过）：

| 列 | 用途 |
|---|---|
| `ledger_state` | `on_disk` / `purged` / `ghost_src_missing` / `ghost_never_copied` / `ghost_target_missing`；对账结果回写，**不删行** |
| `last_seen_at` | 最后一次在磁盘上确认存在的时刻，用于区分「刚丢」与「早就没了」 |
| `dst_bytes` | 成品文件真实字节数（`stat` 写入），与 `size`（源文件体积）分开，避免体积虚增 |

注意 `size` 与 `dst_bytes` 语义不同：`size` 在转换批次里记的是**源文件**（PDF/epub）体积，成品 txt 只有几十 KB。核对体积一律用 `dst_bytes` 或现场 `stat`，别用 `size`。

`entry_crc` 是 ZIP central directory 的 CRC32；它**必须与 `entry_name` 一起**才构成稳定标识（不同书名可能正文相同、CRC 相同，只用 CRC 会让 checkpoint 互相顶掉）。内容哈希仍以 `sha256` 为准（CRC32 只用于索引，不用于校验）。

## 成品库台账：表 `books`（G1/G3 实战，位于 `<成品目录>/_meta/library.sqlite`）

工作区 `state.sqlite` 的 `files` 表管"源文件与决策"；**成品库另有一个 `library.sqlite` 的 `books` 表管"已入库成品"**，两者不是一回事。常用列：`id` / `batch`（`G1`/`G3`…）/ `title` / `dest_rel`（相对成品库的路径）/ `bytes` / `sha256` / `state` / `note` / `created_at`。

**`state` 语义（必守，G3 曾因没维护它导致同路径双 `ok`）**：

| state | 含义 | 使用时机 |
|---|---|---|
| `ok` | 成品在盘、台账有效 | 入库校验通过后 |
| `replaced` | 旧版已被更全版替换，记录留痕 | 替换分支：旧版移入隔离区后，把旧记录按归一化路径匹配后改此值 |
| `purged` | 旧版已被替换且隔离件已清理 | 隔离区清空后 |
| `failed` / `pending` | 入库未完成 | 失败续跑用 |

**两条铁律**：
1. `dest_rel` 的路径比较、UPDATE 匹配**一律 `os.path.normcase(os.path.normpath(p.replace('/', os.sep)))`** 后再比。G1 批次写的是反斜杠、G3 写的是正斜杠，直接 SQL `WHERE dest_rel=?` 会匹配 0 行——结果就是旧记录仍是 `ok`，同一成品出现两条 `ok`（G3 实测 6 条，全靠这条才查出来）。
2. 最终一致性断言要加一条：**归一化后 `state='ok'` 的 dest_rel 无重复**。只查"磁盘缺失 0"会发现不了重复记录。

批量修 state 前先备份 `library.sqlite`，并用 `WHERE id IN (...)` 明确列出要改的记录，逐条核对后再 commit。

## 清单 CSV（全部由数据库导出，永不反向写回）

放在 `00_manifest/` 与 `01_queue/`：

| 文件 | 内容 |
|---|---|
| `inventory.csv` | 只读盘点全量文件（压缩包只登记外壳） |
| `archive_probe.json` / `archive_entries.csv` | 压缩包只读探查汇总 / 逐条目清单 |
| `archive_extract_report.csv` | 流式抽取结果、编码、SHA256、失败原因 |
| `plan_latest.csv` | 待复制/归位计划 |
| `manifest_final.csv` / `manifest_rebuild.csv` | 成品清单（id, src_path, dst_path, size, title, sha256） |
| `excluded.csv` | 非小说/损坏等排除项 |
| `dup_groups.csv` | 去重分组 |
| `copy_failed.csv` | 复制失败项 |
| `deletable_verified.csv` | 删除白名单（三方哈希通过） |
| `hold_problems.csv` | 异常/暂缓项 |
| `sources.csv` / `stats.json` | 源统计、总体统计 |

CSV 统一 `utf-8-sig` 编码、`newline=''`，方便 Excel 直接打开。

## 成品目录模板（7 大类，实战定稿）

```
<成品根>/版权著作&小说/
├── 01_中国古典文学/       四大名著 / 古典小说 / 史书国学
├── 02_武侠与仙侠/         金庸全集 / 古龙全集 / 梁羽生温瑞安等 / 现代武侠 / 仙侠修真
├── 03_人物传记与纪实/     历史人物传记 / 现代商业政治人物 / 演艺文化名人 / 回忆录与纪实文学
├── 04_外国文学经典/       欧美文学 / 日本文学 / 俄国苏俄文学 / 其他地区文学
├── 05_中国现代文学/       现当代名家
├── 06_网络文学/           玄幻奇幻 / 仙侠武侠 / 都市青春 / 历史军事 / 科幻灵异悬疑 /
│                          言情宫斗 / 耽美 / 同人衍生 / 竞技 / 未分类
└── 06_网络文学/_inbox/    低置信预标注（按猜测类分目录，人工批量确认）
└── 07_工具书与杂项/       写作指导 / 哲学心理学社科
```

- 空脚手架目录也要建出来，方便以后填充。
- **「耽美」与「同人衍生」必须分开**（2026-11-21 用户拍板）。BL 文（主受/双男主/信息素/
  男妻/攻受）与男频 IP 衍生（火影/宝可梦/原神/奥特曼/斗罗/星穹铁道）按受众完全是两类，
  混在一格会让目录没法用。故网络文学下由 8 类变 9 类。
- **低置信的书不进「未分类」黑洞，而是进 `_inbox/<猜测类>/`**：分类器给出最佳猜测并打
  `conf=low` 标记，人工按目录批量确认/拖走，比逐本读正文快得多。实测低置信猜测命中率
  约 48%，即「按目录扫一眼、把不对的拖走」比「一本本判」省 60% 以上。
  只有彻底无信号（全 500 本里仅 12 本）才落「未分类」。
- 映射表必须覆盖**所有**题材；实战曾漏掉「竞技」导致 628 本掉进未分类。
- 实战最终分布（30,006 本）：01=125、02=83、03=19、04=730、05=227、06=28,814、07=8，其中 `06/未分类` 仅 32 本。

## 目录与路径注意事项

- 用 `os.path.join` 拼接，不要把 `/` 直接塞进路径字符串；Windows 上 `os.makedirs` 会把 `/` 归一成嵌套目录，但数据库里会留下带 `/` 的怪字符串，后续 `split(os.sep)` 会失效。
- 判断路径归属时统一 `os.path.normcase(os.path.normpath(p.replace('/', '\\')))` 再做差集，否则 `/` 与 `\`、盘符大小写会造成假差集。
- SQL 的 `LIKE` 会把反斜杠当转义符；涉及 Windows 路径的筛选改用 Python 侧字符串判断。
- 冲突落位用唯一后缀 `__2`，并同步写回数据库，否则会出现磁盘有文件、数据库指向旧名的不一致。
