# 大批量小说库整理 Skill（WorkBuddy）

> 一个给 AI Agent 用的 skill：把数万到十万级下载的小说整理成可长期维护的私人书库——只读盘点、按作品去重、阅读理解分类、多版本内容质量选优、按终局目录一次归位、SHA256 三方校验、最后安全清理源副本；也管理已成形的多根书库的长期台账（跨根去重、回收站清理、新批次入库）。
> MIT 协议，免费使用、可自由修改与分发。

## 它解决什么

小说下载攒到几万本时，手工整理不可行，而"直接写个脚本删掉重复文件"又极度危险——本机实测踩过的坑包括：同名书只有约 20% 是字节级重复、GBK 好书被误判成乱码、删了但空间没释放（进了界面不可见的回收站）、台账数量与磁盘对不上、替换项被通用跳过逻辑挡掉……

这个 skill 把多轮实战（G1/G2/G3/H2 等批次，累计 55 万+ 条台账记录）验证过的流程固化成**可复用原则 + 参数化脚本**：前半段全只读、先把成品副本校验全、不可逆的删除永远排在最后且可回滚，每一步都有断言。

## 快速开始

### 安装

把本仓库放到 WorkBuddy 的用户级 skill 目录：

```bash
git clone https://github.com/tswyg-xywp/novel-library-organizer-skill.git \
  ~/.workbuddy/skills/novel-library-organizer
```

重启 Agent 让它加载 skill。之后用自然语言触发即可：

```
新下载了一批小说，整理进书库并删掉源文件
帮我把 G/E 两个书库里跨根的重复副本清掉，_待确认 的不要动
回收站显示是空的但空间没释放，清一下 $I/$R
```

### 触发场景

- 整理小说、小说库、新一批下载好了、去重、分类、未分类太多
- 保留内容最全的版本、md 转 txt、扫描 PDF、GBK 乱码复核、`.tmp` 残本
- 删了但空间没释放、库里的数量跟磁盘对不上、补录批次、章节碎片拼合
- 跨根重复、回收站是空的但占空间、多块盘的新批次入库分流

**不适用**：单本/几十本的小批量、Calibre 书库管理、PDF 全文 OCR、非小说资料归档、普通下载目录清理。

## 仓库结构

```
SKILL.md                     核心指令：不可违背的原则、运行清单、分期工作流、门禁、复用资产
references/
  principles.md              完整原则定稿与用户决策记录
  workflow.md                逐阶段命令、产出、校验点
  schema.md                  SQLite 真实列、清单格式、7 大类目录模板
  classification.md          阅读理解分类法、证据优先级
  classifier_tuning.md       规则分类器调优手册（三指标口径、八类误判根因）
  quality_selection.md       作品归一、内容质量打分、选优护栏
  text_integrity.md          乱码真伪、同书判定三判据
  archives.md                压缩包只读探查与流式抽取
  ebook_conversion.md        电子书转换与入库四通道
  reconciliation.md          账实对账、补录批次、碎片拼合
  multi_root.md              多根书库第二套台账、跨根去重、回收站、新批次入库
  safety.md / checkpoints.md / pitfalls.md / evaluations.md / to_txt.md
scripts/
  30+ 参数化脚本，详见 SKILL.md「复用资产」一节
```

## 两套台账，不要混用

| | 单源批次流水线 | 多根书库长期台账 |
|---|---|---|
| 数据库 | `state.sqlite` / `files` 表 | `library.sqlite` / `books` + `book_locations` |
| 用途 | 一批下载 → 成品归位 | 已成形的多根书库（G/E/G2）登记与去重 |
| 去重层 | 作品级 / 内容级 | 字节级硬重复（同 SHA256 多位置）+ 内容级软重复 |
| 相关脚本 | `organize_lite.py`、`compare_texts.py`、`score_work.py` | `multi_root_scan.py`、`crossroot_dedup.py`、`new_batch_ingest.py`、`content_dedup.py` |

内容级去重 `content_dedup.py` 是只读报告工具：找出「同书不同字节 / 同书不同完整度」的软重复（字节级会漏判），
规范化 hash + 相似度 + 扩展版本检测，模糊组需人工复核，绝不自动删文件。借鉴自 GitHub 同类项目，详见 `references/lessons_from_upstream.md`。

## 关键原则摘要

1. 不可逆动作排最后：副本 100% 校验通过前不删源；删除前出清单、加粗警告、明确确认。
2. 先在只读阶段定死终局目录结构与分类体系，再搬第一个文件。
3. 去重只标记、不删除；区分「文件级重复」与「作品级重复」两层。
4. 本地 SQLite 是唯一事实源，CSV 只是导出快照，永不反向写回。
5. 磁盘是事实、台账是假设；账实不符先归因，路径比较一律 `normcase + normpath`。
6. 断点续跑与幂等：长任务写 checkpoint，重跑是 no-op，不重复移动/删除。
7. 跨根去重时 `_待确认` 目录整组保护，删前逐个重算 SHA256，`BLOCK` 不删。

完整原则与每阶段的断言见 `SKILL.md` 与 `references/principles.md`。

## 隐私与脱敏

本仓库只含通用流程与参数化脚本，**不含任何个人信息、真实姓名、手机号、账号凭据或本机台账数据**。
仓库里出现的盘符路径（`E:\`、`G:\`、`G2`）和目录名（如版权著作&小说）仅为示例占位，请按自己的环境替换。

`.gitignore` 已默认排除台账数据库（`*.sqlite`/`*.db`）、清单（`*.csv`/`*.jsonl`）、日志、`00_manifest/`、备份目录，以及密钥/凭据/个人信息类文件。提交前请自查：

```bash
# 推送前扫描敏感信息（有输出即需处理）
grep -rniE "1[3-9][0-9]{9}|ghp_|github_pat_|password\s*=|BEGIN .*PRIVATE KEY" \
  --include="*.md" --include="*.py" .
```

git 提交作者使用 GitHub 的 `noreply` 邮箱，不暴露真实邮箱。

## 许可

MIT © 2026 tswyg-xywp
