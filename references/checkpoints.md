# 断点续跑、幂等与可观测性

借鉴对象：Amazon Quick `resilient-skills`、Anthropic 官方 best practices 的 plan-validate-execute 与 workflow checklist、`checkpoint-resume-long-job`、以及中文实战里「3000 个文件归档」与「四小时批量任务死在 98%」两篇的经验。这些坑我们在 3 万文件删除任务里几乎全踩过：脚本被重启多次、进度靠日志猜、每批 10 个跑了 1.5 小时、词表改版后旧分类结果混进新批次。

## 一、三条硬规矩

1. **状态只存一份**。已完成集合（done set）由 append-only 结果日志反算，是唯一事实。内存计数器、进度条、heartbeat 百分比全是派生值，丢了无所谓，不要另存一份状态去和日志对账。
2. **每完成一个单元就写一次**。不要「跑完再统一写」——中断时已完成的工作必须留下痕迹。写盘粒度是每条/每批，不是整个任务结束。
3. **幂等键包含规则版本**。键 = `内容标识 + 规则版本哈希`。词表、阈值、分类映射、脚本逻辑任一改动，旧 checkpoint 自动作废，从零重算。否则会出现「新旧两套规则各占一半」且极难解释的结果。
   - **但「修脚本 bug」不等于「改规则」**：`rules_hash([__file__])` 把整个脚本字节算进去，修一个 `except` 分支也会变哈希，直接补跑会认定「已完成 0」而把整批重转。给转换/入库脚本加 `--ck-key` 显式指定旧断点目录，只有**规则语义真的变了**才主动作废重算；同时提供 `--retry-failed` / `--retry-match`，让 `result=ok` 才算完成、只重排指定类别的失败项。
   - done set 用**最后状态优先**：同一 id 可以有多行（先 fail 后补跑 ok），按最后一行判定，补跑成功 append 一行即可覆盖旧 fail，不要去改写历史行。

## 二、done set 的形状

```
logs/checkpoints/<stage>/<rules_hash>/
├── done.jsonl              # append-only，每行 {"id":..., "ts":..., "result":"ok|fail", "reason":...}
├── failed.jsonl            # 失败项单独留痕，便于批末汇总
└── meta.json               # stage 名称、规则版本哈希、起止时间、计数快照
```

- 待办集合 = 全部输入 − done set。任务跑了多久、死在哪都不重要，**由集合说了算**。
- `rules_hash` 由 `run_state.py` 根据规则文件/脚本内容计算，写到目录名里。
- 压缩包条目是一等公民：幂等键 = `archive_path + '|' + entry_name + '|' + entry_crc + '|' + rules_hash`，checkpoint 落在 `logs/checkpoints/archive_extract/<rules_hash>/done.jsonl`。**条目名必须进键**：不同书名但正文相同（CRC 相同）的条目只用 CRC 会互相顶掉，重跑时静默少处理几本。
- 恢复时逐行解析 JSONL；**最后一行可能是半行**（断电恰好写了一半），解析失败就砍掉并重跑那一条。不要因为一行坏掉就丢整份日志。

## 三、失败分级（与用户「失败即停」原则的衔接）

用户原则是「小批量失败即停」，这里不推翻，只做**分类**，避免单本瞬时错误把整批卡死：

| 类型 | 例子 | 处理 |
|---|---|---|
| 系统性失败 | 路径越出允许根目录、成品副本缺失、SHA256 不符、主库异常、磁盘掉线 | **立即停机**，保留现场，人工介入 |
| 单本瞬时失败 | 文件被占用、临时权限错误、偶发 I/O | 重试 **1 次**；仍失败则标 `[✗]` + 原因，继续本批 |
| 无需处理 | 源已不存在但成品副本哈希完好 | 标 `[ ]` 跳过，不计失败 |

约束：
- 不回滚本批已完成项。
- 批末必须重显计数：`成功 N / 失败 M / 剩余 K`。
- 任何计划项最终必须落在 `[x]` / `[✗]` / `[ ]` 之一，**绝不静默消失**。
- 最终报告要有「需关注项」小节，逐条列出 `[✗]` 及原因；为空则省略该小节。
- **停机也必须落盘报告**：`except ...: return 2` 这类提前返回若跳过报告写入，内存里已完成的逐本结果就永久丢了（实测 2,805 本全跑完却只有退出码 2）。任何提前退出前，先把未收集的 future 补齐成 `[✗]` / `[x]` 并写出 CSV；报告只依赖 `probe 清单 + checkpoint + 产物目录` 时，还应能从这三者**重建**，不要把它当唯一事实源。

## 四、批次与长任务

- 每批 **100–200 个**，批后复核并重显计数。每批 10 个在 3 万文件上实测约 1.5 小时，过保守。
- 单个长任务拆成能在时限内结束的单元；后台任务启动前确认**没有同名实例在跑**。
- 长会话里每完成一个阶段，在回复里 re-anchor：「已完成 1–N，现在做 N+1」。SKILL.md 的运行清单就是为此存在。
- 指令要写到「较弱的模型也能照做」的明确程度，不要依赖未言明的默认行为。

## 五、可观测性

每个阶段记录 `in / out / rejected` 三个计数并写进 `meta.json`。**静默处理 0 条却报成功，是代价最高的一类 bug**（data-pipelines 实践里明确点名）。阶段断言见 `verify_stage.py`。

恢复之后做一次**对账**：随机抽 200 条 ID，确认能在结果文件里查到且内容可解析。没有这个样本级抽检，「集合等于真实进度」就只是信仰。

## 六、用 run_state.py

```bash
RULES="scripts/organize_lite.py scripts/delete_f_sources.py"   # 词表/映射/脚本都算规则

# 查看某阶段进度（只读）
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES --status

# 生成待办集合：待办 = 全部 − done（--apply 才写文件）
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES \
  --input <全量清单> --pending-out <待办清单> --apply

# 每批完成后追加记录（--apply 才写）
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES \
  --mark <本批成功清单> --result ok --apply
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES \
  --mark <本批失败清单> --result fail --reason "文件被占用，重试 1 次仍失败" --apply

# 恢复后抽样对账（只读）
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES \
  --reconcile --sample 200

# 日志最后一行损坏时显式修复
python scripts/run_state.py --work <工作区> --stage delete --rules $RULES \
  --repair --apply
```

**`--rules` 必须传**，否则 `rules_hash` 只由阶段名决定，词表改版后旧 checkpoint 不会作废——这正是「新旧规则结果各占一半」的成因。脚本只操作 checkpoint 日志，永远不移动或删除小说文件；所有写动作都要显式 `--apply`。

## 七、不要做的事

- 不要用「数据库自增 ID」当唯一键：规则一改，旧 ID 仍指向旧结果。
- 不要把进度百分比写进第二份状态文件再与日志同步。
- 不要在 JSONL 最后一行损坏时整份丢弃。
- 不要因为单本失败就回滚整批，或把失败项从清单里删掉假装没发生。
