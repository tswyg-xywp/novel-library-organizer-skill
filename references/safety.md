# 安全与回滚手册

借鉴对象：`Dr-P-Akbari/ebook-library-organizer` 的 quarantine 模型与 per-operation log。核心差别是**用户已明确选择「直接永久删除」来释放空间**，所以本 skill 默认仍走白名单删除；隔离区是扫描版 PDF、中间态 PDF、被替换旧版本的默认落点，也是删除前可选的可反悔档位。

## 一、备份等价条件（Phase 0 的硬闸门）

不要接受「应该有备份吧」这种口头确认。只有满足下面任一条才算有备份：

1. 源目录在**另一块物理磁盘**上有独立副本；或
2. 成品副本已生成，且逐本 SHA256 与源文件一致、主库记录一致（三方哈希通过）。

第 2 条是本流程实际采用的等价条件。注意：**E 盘成品如果就是唯一完整副本，那么在它自身被验证之前，不构成备份**——所以「先转 txt 再删 md」这类同盘替换必须先出 txt、验证无损、隔离旧版，最后才允许删。

## 二、隔离区布局

所有「暂时不删但也不该留在主流程里」的东西进隔离区，不混进成品目录：

```
<工作区>/_quarantine/
├── scanned_pdf/          # 无文本层，等待用户确认删除（附判定依据 CSV）
├── intermediate_pdf/     # 有文本层但不达标，待人工判定
├── replaced_old/         # 被更高质量版本替换的旧文件，确认前不删
├── conflicting_names/    # 目标同名冲突的副本
├── archive_encrypted/    # 加密压缩包条目，不猜密码
├── archive_suspicious/   # 超大条目 / 压缩比异常 / 路径越界 / 读取异常
└── hold_problems/        # 校验异常项，一律不删不动
```

规则：
- 隔离区**只增不减**，除非用户明确点头。
- 每个隔离文件在 `00_manifest/quarantine.csv` 里有一行：`src_path, dst_path, reason, batch_id, ts, sha256`。
- 扫描版 PDF 通常从未入库、没有副本，**删除即永久丢失**；优先先进 `scanned_pdf/`，再由用户决定何时清空。
- 隔离区不参与作品级去重、不进主库、不计入成品总数。

## 三、逐操作日志（回滚依据）

每个会改变磁盘状态的阶段都写一份 append-only CSV，一行一个操作：

| 阶段 | 日志文件 | 每行字段 |
|---|---|---|
| 归位/移动 | `logs/relocate_executed.csv` | `id, src, dst, sha256, ts` |
| 结构重建 | `logs/rebuild_executed.csv` | `id, src, dst, target_category, ts` |
| 二次细分 | `logs/refine_executed.csv` | `id, src, dst, signal, ts` |
| 复制入库 | `logs/copy_executed.csv` | `id, src, dst, sha256, size, ts` |
| 压缩包流式抽取 | `00_manifest/archive_extract_report.csv` | `archive, entry, size, result, reason, encoding, sha256, dst` |
| 删除源 | `logs/delete_f_sources.log` / `delete_executed.csv` | `id, src, dst, size, ts, result` |

这份日志的用途不是审计，是**能撤回来**：发现某条规则错了，按日志把那一批文件原路移回，而不是在资源管理器里手工翻。

## 四、逐阶段反向操作

| 阶段 | 反向操作 | 前置条件 |
|---|---|---|
| 7 删源 | **不可直接反向**。只能从成品目录复制回源路径，靠 `delete_executed.csv` 里的 `src` + `dst` | 成品副本仍完好 |
| 5 归位 | 读 `rebuild_executed.csv` / `relocate_executed.csv`，按行把 `dst` 移回 `src` | 主库 `dst_path` 同步回滚 |
| 4 复制入库 | 删除成品副本即可，源文件从未动过 | 源文件仍在原位 |
| 4' 压缩包抽取 | 删除抽出的新文件；原压缩包从未动过，无需恢复 | 按 `archive_extract_report.csv` 的 `dst` 定位 |
| 3/2 分类去重 | 只改主库标记，回滚 = 恢复上一版数据库快照 | 改库前先 `cp state.sqlite state.sqlite.bak` |
| 隔离动作 | 从 `quarantine.csv` 按 `dst` → `src` 移回 | 隔离区未被清空 |

**改主库前一律先复制一份 `state.sqlite.bak`。** 数据库是唯一事实源，它坏了比文件放错位置更麻烦。

## 五、删除纪律（用户已确认，不可简化）

1. 只读生成确切清单：路径、大小、数量、可释放空间、判定依据。
2. 全量双向 SHA256：源文件 = 主库记录 = 成品副本，三方一致且异常清单 0 条。
3. 同时生成**必须保留清单**（非小说、去重副本、辅助文件），确认一个都不在待删集合里。
4. 加粗不可逆警告 + 用户明确点头。
5. 执行：**先跑删除通道探测**（`purge_files.py --mode probe`）→ 严格白名单、限定源根目录、100–200 个/批、批后复核、系统性失败即停。
6. 只清理因此变空的目录；不碰还有文件的目录。
7. `final_check.py` 收尾。

「源已不存在但成品副本完好」归为**无需删除**，不是异常；但必须用真实磁盘视图复核，沙箱/缓存视图会骗人。

## 六、出问题时怎么办

1. **停**。不要再跑任何脚本，尤其不要「再试一次」——实战中命令重试让删除脚本起了多个实例。
2. 看最近一份日志的**最后一行**，那是最后一次成功操作的位置。
3. 对照 `state.sqlite.bak` 与备份副本，确认主库与磁盘差在哪。
4. 只有一个实例在跑时才恢复；恢复靠 checkpoint 的 done set 跳过已完成项（见 `checkpoints.md`）。
5. 把日志附上说明，不要静默重试掩盖问题。

## 七、这套流程永远不会做

- 永久删除未经白名单校验的文件
- 覆盖目标同名文件（冲突一律加唯一后缀并记日志）
- 就地改写文件内容而不留原件
- 触碰用户没有明确传入的路径
- 在用户划定的「下载中，别碰」目录里做任何写操作
- 运行 `.exe` / `.bat` / `.scr` 自解压或可执行文件（只按容器只读解析）
- 整包 `extractall()` 到空间不足的盘，或把解压目录直接当成品库
- 在包内全部 keeper 校验通过之前删除原压缩包（包是唯一容器，删了无法回滚）

## 八、删除通道与回收站语义

「命令返回 0」与「文件真的没了、空间真的回来了」是两件事。本机实测：`Remove-Item`、`os.remove` 都可能把文件送进回收站，路径消失、逐条 `stat` 也不存在，但可用空间纹丝不动。所以删除是一套四步动作，不是一条命令。

### 8.1 通道对比

| 通道 | 吞吐 | 是否进回收站 | 适用 |
|---|---|---|---|
| `ctypes` → `DeleteFileW` | 与 `os.remove` 同量级 | 实测 C 盘真删、空间立即回收；E/G 等盘需单独探测 | 默认删除引擎；能绕开 Python 层的 delete 钩子 |
| `os.remove` | 346 ms ~ 5.6 s/个（云端盘带 stat 回查） | C 盘实测真删；E/G 盘实测进回收站 | 小批、本地盘 |
| `Remove-Item -Force` | 快，但受 shell 回收站策略接管 | 会进（E / G 均实测） | 只作为"移入回收站"的显式选择 |
| `shutil.move` 同盘 rename | **3.7 ms/个**，快 40–100 倍 | 不删，只是改名 | 上万本时的首选：先移进 `_待删/`，再由用户一次性清 |

**是否进回收站是逐盘属性，不是逐命令属性**。别拿一块盘的结论套另一块盘，每块盘开工前各跑一次 `--mode probe`。

顺序原则：**能移就别删**。移到 `_待删/` 保留了"源→新"映射，可无损回滚；真正的删除留给最后一步、留给更少的文件。

### 8.2 四件套（缺一不可）

```bash
# 1) 探测：这块盘的删除到底是永久删还是进回收站
python scripts/purge_files.py --mode probe --probe-dir <目标盘>/_purge_probe --probe-n 20
# 2) 分批删（默认 dry-run，--apply 才真删；--settle-sec 等空间回收）
python scripts/purge_files.py --mode delete --manifest deletable_verified.csv \
    --roots <源根目录> --batch 150 --settle-sec 10 --apply --log logs/purge.jsonl
# 3) 终态反查：不信返回值，逐条 stat
python scripts/purge_files.py --mode verify --manifest deletable_verified.csv --out purge_state.csv
# 4) 回收站归属核验；只清本次删除的条目
python scripts/purge_files.py --mode recycle --drive G --manifest deletable_verified.csv \
    --empty matched --apply
```

**空间断言**：`预期释放 = Σ size`，`实际增量 = 删除后可用 − 删除前可用`。三个要点：
- 探针基线取在**写入之后**（以创建前为基线会永远测出 0）；
- 删除后**轮询**到回收 ≥90% 或超时（默认 10 s），只看一次读数会把延迟当失败；
- 样本 ≥50 MiB，否则信号被系统活动噪声淹没。

增量仍不达预期时先看回收站条目增量：增加了 → 进回收站，按清单定向清空；没增加 → 是句柄/安全软件/快照，清空回收站无用，换引擎或换盘。

### 8.3 回收站归属核验（清空前必做）

回收站是**跨批次共享**的，整盘清空会连带删掉用户历史删除。按 `$I` 元数据解析归属：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u64 | 版本（2 = Unicode 长路径） |
| 8 | u64 | 文件大小 |
| 16 | u64 | 删除时间（FILETIME，1601 起 100ns） |
| 24 | u32 | 原始路径字符数（含结尾 NUL） |
| 28 | UTF-16LE | 原始路径 |

`$I` 与 `$R` 成对、共用扩展名 —— 「5,470 个 .epub」实际只是 2,735 个文件。核验通过的两个条件：**删除时间集中在本次操作的那几分钟** + **原始路径 100% 落在白名单内**。任一不满足就只按 `$R` 名精确清，绝不整盘 `Clear-RecycleBin`。

### 8.4 失败即停的边界

- 系统性（越界路径、白名单缺失、主库异常、回收站归属不明）→ 立即停机，先补状态报告。
- 单本瞬时（占用、权限、云端盘读超时）→ 重试 1 次，标 `[✗]` 记原因继续，不回滚已完成项。
- **任何情况下都不许**用 `rm -rf` / `del /S /Q` / 通配符批量删除；不可逆动作只走白名单清单。
