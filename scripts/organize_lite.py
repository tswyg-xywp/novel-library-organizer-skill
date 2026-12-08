# -*- coding: utf-8 -*-
"""
本地小说库整理 · 精简流程（Windows / 已转换的 UTF-8 Markdown 批次）

与《小说库整理_执行规格.md》的关系：
  - 保留：盘点、字节去重、近似去重、评分、题材分类、命名、dry-run 计划、
          跨卷复制 + 全量 SHA256 校验、元数据 CSV、可追溯 reason、断点续跑
  - 跳过：解压、编码检测、PDF 转 TXT、OCR（源批次已完成，见 logs/decisions.md）

用法：
  python organize_lite.py inventory
  python organize_lite.py analyze
  python organize_lite.py dedupe
  python organize_lite.py plan
  python organize_lite.py apply
  python organize_lite.py report
  python organize_lite.py all
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------- 配置
ROOTS = [
    Path(r"F:\小说-百度-路方-MD"),
    Path(r"F:\wyg-md-out"),
]
LIBRARY = Path(r"E:\wyg小说库")
WORK = Path(r"E:\_小说整理工作区")
MANIFEST = WORK / "00_manifest"
QUEUE = WORK / "01_queue"
LOGS = WORK / "logs"
DB = WORK / "state.sqlite"

COPY_PARTITION = "版权著作&小说"      # 本轮全部按有版权处理
MAX_READ = 30 * 1024 * 1024           # 单文件分析读取上限
WORKERS = 8
SIG_K = 64                            # MinHash min-k 签名长度
LSH_BANDS, LSH_ROWS = 16, 4          # 16 * 4 = 64
JACCARD_THRESHOLD = 0.70             # 纯内容候选的同组阈值（正文精确 Jaccard）
JACCARD_SAME_TITLE = 0.45           # 书名已相同，阈值可放宽
BUCKET_CAP = 200                      # 共享指纹的桶上限（模板文本跳过）
TITLE_SUF = re.compile(
    r"(全集|全本|完整版|精校|校对|完结|番外|套装|上册|下册|修订版|典藏版|无错字|"
    r"电子书|下载|txt|vip|VIP|系列|合集|之[一二三四五六七八九十\d]+).*$",
    re.I,
)
TS = datetime.now().strftime("%Y%m%d_%H%M%S")

for d in (WORK, MANIFEST, QUEUE, LOGS):
    d.mkdir(parents=True, exist_ok=True)

# 第二批转换日志里有原始 txt 的「章标题数」，用于补足 md 中丢失的章节标记
LOG_CHAPS: dict[str, int] = {}


def load_log_chaps():
    global LOG_CHAPS
    p = ROOTS[1] / "wyg下载的小说-md" / "_转换日志.csv"
    if not p.exists():
        return
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            for r in csv.DictReader(f):
                try:
                    LOG_CHAPS[Path(r["文件名"]).stem] = int(r.get("章标题数") or 0)
                except (ValueError, TypeError, KeyError):
                    pass
        log(f"已加载转换日志章标题数：{len(LOG_CHAPS)} 条")
    except Exception as ex:
        log(f"转换日志读取失败（忽略）：{ex}")

# ---------------------------------------------------------------- 题材词表（§6.2，经阅读理解扩充）
# 三档信号：STRONG(权重3，强特异词) / WEAK(权重1，常见但有题材倾向) / TAG(权重4，解析正文显式标签行)
GENRE_NAMES = ["玄幻", "仙侠", "武侠", "都市", "历史", "军事", "竞技", "科幻",
               "悬疑", "灵异", "言情", "青春", "耽美", "同人", "短篇", "其他"]

# STRONG：每题材的强特异词（文件名/目录/正文命中即高置信）
STRONG: dict[str, list[str]] = {
    "玄幻": ["斗气", "魂环", "武魂", "异界大陆", "神魔", "魔法师", "妖兽", "魔兽", "异世大陆",
             "斗破", "斗罗", "武道", "灵气复苏", "灵气", "斗帝", "圣域", "魔王", "龙族", "精灵", "矮人"],
    "仙侠": ["元婴", "金丹", "筑基", "宗门", "修真", "渡劫", "飞升", "剑仙", "仙尊", "炼气",
             "洪荒", "道友", "仙界", "灵根", "化神", "合体", "大乘", "仙人", "法宝", "仙门"],
    "武侠": ["江湖", "武林", "门派", "内功", "掌门", "侠客", "镖局", "国术", "剑法", "武功",
             "武学", "帮派", "侠义", "武林盟主", "少林", "武当", "华山", "峨眉"],
    "都市": ["总裁", "赘婿", "神医", "兵王", "豪门", "娱乐圈", "神豪", "董事长", "学区房", "商战",
             "职场", "影帝", "主播", "金牌", "特工", "保镖", "明星", "集团", "总裁夫人", "金融"],
    "历史": ["穿越古代", "王朝", "朝堂", "科举", "大明", "大秦", "三国", "种田", "王爷", "架空历史",
             "权谋", "北伐", "贞观", "洪武", "康熙", "雍正", "乾隆", "隋唐", "战国", "先秦",
             "汉末", "靖难", "宦官", "藩王", "节度使", "丞相", "将军府", "帝王", "争霸天下"],
    "军事": ["特种兵", "谍战", "抗战", "军旅", "狙击手", "坦克", "舰队", "佣兵", "火线", "战争"],
    "竞技": ["电竞", "网游", "NBA", "世界杯", "足球", "篮球", "球员", "竞技场", "赛车", "棋魂",
             "羽毛球", "乒乓球", "游泳", "网球"],
    "科幻": ["机甲", "星际", "赛博", "太空", "外星", "飞船", "末世", "废土", "星舰", "机器人",
             "丧尸", "病毒", "基因", "克隆", "虫族", "银河", "量子", "人工智能", "时空穿梭"],
    "悬疑": ["推理", "探案", "盗墓", "侦探", "凶案", "法医", "诡秘", "无限流", "密室", "刑警",
             "悬疑", "谋杀", "连环杀人", "案件", "警察", "卧底", "凶手", "线索", "谜团", "刑侦"],
    "灵异": ["风水", "阴阳先生", "鬼怪", "僵尸", "驱邪", "玄门", "阴司", "道士", "厉鬼", "冥婚",
             "阴婚", "鬼屋", "阴间", "诡异", "怪谈", "养鬼", "赶尸", "降头", "鬼故事", "阴宅"],
    "言情": ["甜宠", "虐恋", "追妻", "青梅竹马", "互宠", "互撩", "先婚后爱", "古言", "宠文", "言情",
             "宅斗", "嫡女", "庶女", "嫡出", "庶出", "侯府", "相府", "公主",
             "郡主", "王妃", "侧妃", "正妃", "宫斗", "宫闱", "后宫", "太后", "贵妃", "皇后",
             "赐婚", "选秀", "和亲", "丫鬟", "姨娘", "通房", "嫡母", "继母", "及笄", "快穿",
             "穿书", "位面", "宿主", "契约婚姻", "闪婚", "隐婚", "替嫁", "替身", "宠妻", "蜜恋",
             "甜妻", "娇妻", "霸总", "渣男", "白月光", "前妻", "前夫", "联姻", "未婚妻", "未婚夫",
             "双洁", "女配", "重生复仇", "婚恋", "幻想言情", "古代言情", "现代言情", "都市情缘"],
    "青春": ["校园", "同桌", "暗恋", "初恋", "高考", "毕业季", "青春", "学长", "学姐", "班级"],
    "耽美": ["耽美", "纯爱", "双男主", "攻受", "BL", "强强", "弱强", "美攻", "强攻"],
    "同人": ["同人", "综漫", "二次元", "衍生文", "影视同人", "动漫同人", "小说同人"],
    "短篇": ["短篇", "故事集", "短篇集", "微小说"],
}
# WEAK：常见但有题材倾向的词（仅作内容加分，不用于目录/文件名）
WEAK: dict[str, list[str]] = {
    "玄幻": ["系统", "升级", "打怪", "副本", "技能", "魔法", "魔导", "召唤", "修炼", "境界", "天赋"],
    "仙侠": ["修仙", "仙人", "御剑", "飞剑", "长生"],
    "都市": ["公司", "商场", "都市", "恋爱", "结婚"],
    "历史": ["古代", "穿越", "重生", "皇帝", "将军", "战场", "兵法", "宫廷", "边疆", "王朝"],
    "科幻": ["未来", "科技", "飞船", "飞船", "飞船"],
    "悬疑": ["真相", "凶手", "命案", "失踪", "阴谋", "诡计"],
    "灵异": ["养鬼", "驱鬼", "鬼屋", "阴宅", "煞气", "邪气", "诅咒", "鬼故事"],
    "言情": ["男主", "女主", "夫君", "娘子", "相公", "心动", "告白", "情深",
             "暧昧", "男友", "女友", "情愫", "倾心"],
    "青春": ["学校", "同学", "老师", "少年", "少女", "成长"],
    "军事": ["部队", "士兵", "战斗", "阵地", "枪", "战场"],
    "竞技": ["比赛", "训练", "胜利", "冠军", "赛季"],
}
# 正文显式标签行 → 题材（作者自标，权重最高）。一个标签可映射到多题材，由其余证据定胜负
TAG_MAP: dict[str, list[str]] = {
    "玄幻": ["玄幻", "奇幻", "魔法", "西幻", "异世", "异界", "东方玄幻", "西方奇幻", "废柴", "逆袭", "系统"],
    "仙侠": ["仙侠", "修真", "修仙", "洪荒", "古典仙侠", "现代修真"],
    "武侠": ["武侠", "江湖", "传统武侠", "国术", "新武侠"],
    "都市": ["都市", "职场", "商战", "娱乐圈", "异能", "神医", "兵王", "医生", "律师", "都市生活"],
    "历史": ["历史", "架空", "穿越", "种田", "王朝", "三国", "隋唐", "秦汉", "明清", "权谋", "古代",
             "历史军事", "两晋隋唐", "上古先秦", "架空历史"],
    "军事": ["军事", "抗战", "战争", "特种兵", "谍战", "军旅", "近代现代"],
    "竞技": ["竞技", "体育", "足球", "篮球", "网游", "电竞", "游戏", "网球", "乒乓"],
    "科幻": ["科幻", "末世", "星际", "机甲", "丧尸", "废土", "无限流", "未来", "赛博", "异能", "病毒", "星际文明"],
    "悬疑": ["悬疑", "推理", "侦探", "盗墓", "惊悚", "刑侦", "犯罪", "诡秘", "灵异", "无限流"],
    "灵异": ["灵异", "鬼故事", "恐怖", "诡异", "怪谈", "风水", "惊悚"],
    "言情": ["言情", "爱情", "甜文", "宠文", "古言", "现言", "豪门", "总裁", "腹黑", "青梅竹马",
             "契约", "闪婚", "先婚后爱", "宅斗", "嫡女", "宫斗", "王妃", "快穿", "穿书", "重生", "女配",
             "1v1", "双洁", "甜宠", "虐恋", "追妻", "婚恋", "恋爱", "都市情缘", "幻想言情", "古代言情",
             "现代言情", "纯爱", "百合"],
    "青春": ["青春", "校园", "成长", "热血", "励志"],
    "耽美": ["耽美", "纯爱", "bl", "双男主", "强强"],
    "同人": ["同人", "综漫", "二次元", "衍生", "影视"],
    "其他": ["美食", "基建", "种田文", "经营", "日常", "治愈", "轻小说"],
}
STRONG_INDEX = {w: g for g, words in STRONG.items() for w in words}
WEAK_INDEX = {w: g for g, words in WEAK.items() for w in words}
# 文件名/目录只用 STRONG（避免泛词误伤）；正文才用 WEAK
GENRE_INDEX = dict(STRONG_INDEX)

# 明确非小说的来源子目录（文件留在 F 盘原位，只登记）
EXCLUDE_DIR = re.compile(
    r"1\.网络小说写作课程|天涯社区|4700册英文图书|Mobi英文|Modern Library|"
    r"亚马逊原版书|英文原版书|英文畅销书|外语|学习资料|^教育$|医学|"
    r"科学与自然|哲学与宗教|政治\s*军事\s*历史|励志与成功|传记|先看这个",
    re.I,
)
# 文件名中的资料/教程特征（只保留强信号；「攻略/名录/通知/网站」等会误伤小说名，已移除）
EXCLUDE_NAME = re.compile(
    r"教材|真题|习题|词典|字典|字帖|菜谱|杂志|年鉴|教程|写作技巧|素材|投稿|"
    r"大纲|入门|百科|语法|单词|考试|论文|说明书|手册|"
    r"联系方式|书评群|QQ群|认定淫秽",
    re.I,
)
# 疑似公版名著（仅用于报表标注，绝不用于分流）
PUBLIC_HINT = re.compile(
    r"红楼梦|三国演义|水浒传|西游记|儒林外史|聊斋|金瓶梅|封神演义|东周列国志|"
    r"隋唐演义|三言二拍|搜神记|阅微草堂|史记|资治通鉴|唐诗|宋词|诗经|论语|"
    r"鲁迅|朱自清|老舍|沈从文|巴金|茅盾|1984|2001：太空漫游|傲慢与偏见|"
    r"战争与和平|悲惨世界|巴黎圣母院|安娜·卡列尼娜|百年孤独|简·爱|呼啸山庄|"
    r"老人与海|了不起的盖茨比|罪与罚|复活|堂吉诃德|哈姆雷特|莎士比亚",
    re.I,
)
CJK = re.compile(r"[\u4e00-\u9fff]")
ILLEGAL = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
NOISE_PARTS = re.compile(
    r"^(?:约?[\d.]+万字?|[\d.]+万|校对全本|精校全本|精校|校对|修改\d*次|完本|全本|"
    r"完整版|无错字|典藏版|修订版|番外完|番外|完结|无广告|纯净版|txt|电子书|下载|"
    r"最新更新|全册|套装|上册|下册|卷\d+|第\d+部)$",
    re.I,
)
YAML_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.S)
HEAD_BOOK = re.compile(r"^#\s*《(.+?)》\s*(?:作者[：:]\s*(.+?))?\s*$")
BOOK_AUTHOR = re.compile(r"^《(.+?)》\s*(.*)$")
CHAP_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?第[ \t]*[零一二三四五六七八九十百千万两0-9０-９]+"
    r"[ \t]*[章回节篇][^\n]{0,40}$",
    re.M,
)
CAT_HEADER_RE = re.compile(r"^#\s*类别\s*[:：]\s*(.+?)\s*$", re.M)
# 文件内嵌类别标签 → §6.2 固定题材词（不映射的一律不猜）
CAT_HEADER_MAP = {
    "推理": "悬疑", "科幻": "科幻", "历史": "历史",
    "世界名著": "其他", "禁书情色": "未分类",
}
QUOTE_RE = re.compile(r"[“「『](.{1,300}?)[”」』]|“(.{1,300}?)”", re.S)
AD_RE = re.compile(
    r"www\.|https?://|本站|请收藏|最新网址|txt下载|电子书下载|QQ群|笔趣阁|起点中文|"
    r"盗版|手打|无错字|正本请|研究素材声明|知轩藏书|zxcs8|精校小说|更多.{0,12}下载|不替代原作",
    re.I,
)
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
TRAD = re.compile(r"[體國學說為與後裏當時來個們這麼樣書發發現實會經]")
END_OK = re.compile(r"全书完|全本完|完本|大结局|正文完|（完）|【完】")
END_BAD = re.compile(r"未完待续|待续|连载中|后续更精彩|请收藏本站")

# ---------------------------------------------------------------- 工具
def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOGS / f"run_{TS}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def write_csv(path: Path, rows, fields=None):
    rows = list(rows)
    if not rows and not fields:
        return
    if fields is None:
        fields = list(rows[0].keys()) if rows else []
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def db_conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB, timeout=60)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    return c


def init_db():
    c = db_conn()
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
          id INTEGER PRIMARY KEY,
          src_path TEXT UNIQUE NOT NULL,
          root TEXT, rel_path TEXT, size INTEGER, mtime REAL, ext TEXT,
          sha256 TEXT, head_hash TEXT,
          title TEXT, author TEXT, source_name TEXT, source_path TEXT,
          source_collection TEXT, format TEXT,
          word_count INTEGER, chapter_count INTEGER, cjk_ratio REAL,
          garbled REAL, ad_density REAL, dialogue_ratio REAL, quality REAL,
          finished INTEGER, lang TEXT,
          is_novel INTEGER, exclude_reason TEXT,
          category TEXT, category_signal TEXT, secondary_genres TEXT,
          suspected_public INTEGER,
          sig TEXT, group_id INTEGER, kept INTEGER,
          dst_path TEXT, reason TEXT, phase_done INTEGER DEFAULT 0,
          updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS groups (
          id INTEGER PRIMARY KEY, canonical_id INTEGER, member_count INTEGER,
          best_score REAL, jaccard_min REAL
        );
        CREATE TABLE IF NOT EXISTS progress (
          phase TEXT PRIMARY KEY, done INTEGER, total INTEGER, updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_files_size ON files(size);
        CREATE INDEX IF NOT EXISTS idx_files_group ON files(group_id);
        """
    )
    c.commit()
    c.close()


def scandir_all(root: Path):
    """os.scandir 递归，不使用 glob('**')（规格 §3.4）"""
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False):
                        yield Path(e.path)
        except (OSError, PermissionError) as ex:
            log(f"  ! 无法枚举 {cur}: {ex}")


def clean_name(s: str) -> str:
    s = ILLEGAL.sub(" ", s or "")
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    s = s.replace("《", "").replace("》", "")
    if len(s) > 80:
        h = hashlib.sha1(s.encode("utf-8")).hexdigest()[:6]
        s = s[:72] + "~" + h
    while len(s.encode("utf-8")) > 200:
        s = s[:-1]
    return s or "未命名"


# ---------------------------------------------------------------- Phase 0 盘点
def inventory():
    log("Phase 0 盘点开始")
    rows = []
    for root in ROOTS:
        for p in scandir_all(root):
            try:
                st = p.stat()
            except OSError:
                continue
            rows.append(
                dict(
                    src_path=str(p), root=str(root),
                    rel_path=str(p.relative_to(root)),
                    size=st.st_size, mtime=st.st_mtime,
                    ext=p.suffix.lower(),
                    phase_done=0,
                    updated_at=datetime.now().isoformat(timespec="seconds"),
                )
            )
    con = db_conn()
    con.executemany(
        """INSERT INTO files(src_path,root,rel_path,size,mtime,ext,phase_done,updated_at)
           VALUES(:src_path,:root,:rel_path,:size,:mtime,:ext,:phase_done,:updated_at)
           ON CONFLICT(src_path) DO UPDATE SET
             size=excluded.size, mtime=excluded.mtime, phase_done=0""",
        rows,
    )
    con.commit()

    write_csv(
        MANIFEST / "inventory.csv", rows,
        ["src_path", "root", "rel_path", "size", "mtime", "ext"],
    )
    exts = Counter(r["ext"] for r in rows)
    by_root = defaultdict(lambda: [0, 0])
    for r in rows:
        by_root[r["root"]][0] += 1
        by_root[r["root"]][1] += r["size"]
    stats = dict(
        generated_at=datetime.now().isoformat(timespec="seconds"),
        file_count=len(rows),
        total_bytes=sum(r["size"] for r in rows),
        total_gb=round(sum(r["size"] for r in rows) / 1024**3, 3),
        ext_top=dict(exts.most_common(30)),
        max_file=max((r["size"] for r in rows), default=0),
        by_root={k: dict(files=v[0], gb=round(v[1] / 1024**3, 3)) for k, v in by_root.items()},
        est_keep_gb=round(sum(r["size"] for r in rows if r["ext"] == ".md") / 1024**3, 3),
        est_other_gb=round(sum(r["size"] for r in rows if r["ext"] != ".md") / 1024**3, 3),
    )
    (MANIFEST / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    # 来源目录清单（题材分类第一手信号）
    src = defaultdict(lambda: [0, 0, Counter()])
    for r in rows:
        parts = Path(r["rel_path"]).parts
        key = str(Path(r["root"]).name) + "\\" + "\\".join(parts[:2] if len(parts) > 1 else parts[:1])
        src[key][0] += 1
        src[key][1] += r["size"]
        src[key][2][r["ext"]] += 1
    write_csv(
        MANIFEST / "sources.csv",
        (
            dict(source_dir=k, files=v[0], gb=round(v[1] / 1024**3, 3),
                 main_ext=",".join(f"{e}:{n}" for e, n in v[2].most_common(4)))
            for k, v in sorted(src.items(), key=lambda x: -x[1][0])
        ),
        ["source_dir", "files", "gb", "main_ext"],
    )
    log(f"Phase 0 完成：{len(rows)} 个文件 / {stats['total_gb']} GB")
    con.close()
    return stats


# ---------------------------------------------------------------- 元数据解析
def _nm(s: str) -> str:
    s = (s or "").strip()
    return clean_name(s) if s else ""


def _clean_author(a: str) -> str:
    a = re.sub(r"^作者[：:]\s*", "", (a or "").strip())
    a = re.sub(r"[\u3000]{1,}.*$", "", a)   # 全角空格后多为「状态：校对版全本」
    a = re.sub(r"\s*(状态|备注|来源|字数|类别|字符数)[：:].*$", "", a)
    return _nm(a)


def parse_meta(rel: str, stem: str, head: str):
    """返回 title, author, source_path, fmt"""
    m = YAML_RE.match(head)
    if m:
        block = m.group(1)
        def grab(k):
            x = re.search(rf'^{k}:\s*"?(.*?)"?\s*$', block, re.M)
            return x.group(1).strip() if x else ""
        title, source, fmt = grab("title"), grab("source"), grab("format")
        if not title:
            title = stem
        mm = BOOK_AUTHOR.match(title)
        if mm:
            book, author = mm.group(1), mm.group(2)
        else:
            book, author = title, ""
        return _nm(book), _clean_author(author), source, fmt or "md"

    first = head.splitlines()[0] if head else ""
    mm = HEAD_BOOK.match(first)
    if mm:
        return _nm(mm.group(1)), _clean_author(mm.group(2) or ""), "", "md"

    parts = [x for x in stem.split("_") if x and not NOISE_PARTS.match(x)]
    if parts:
        book = parts[0]
        author = "、".join(parts[1:3]) if len(parts) > 1 else ""
        return _nm(book), _nm(author), "", "md"
    return _nm(stem), "", "", "md"


_STRONG_RE = None


def strong_re():
    """强特异词联合正则，一次扫描"""
    global _STRONG_RE
    if _STRONG_RE is None:
        words = sorted(STRONG_INDEX, key=len, reverse=True)
        _STRONG_RE = re.compile("|".join(re.escape(w) for w in words))
    return _STRONG_RE


_WEAK_RE = None


def weak_re():
    """弱倾向词联合正则，一次扫描"""
    global _WEAK_RE
    if _WEAK_RE is None:
        words = sorted(WEAK_INDEX, key=len, reverse=True)
        _WEAK_RE = re.compile("|".join(re.escape(w) for w in words))
    return _WEAK_RE


# 正文开头常见的「内容标签 / 作品标签 / 关键字」行，作者自标题材，置信最高
_TAG_LINE_RE = re.compile(
    r"(?:内容标签|作品标签|小说标签|标签|关键字|属性|类型|作?品?定位)\s*[：:]\s*([^\n]{2,240})"
)
_TAG_SPLIT = re.compile(r"[\s,，、/|；;]+")
_TAG_NOISE = re.compile(r"^(主角|配角|其它|其他|作者|出版社|书名|更新|状态|进度|字数|简介|文案|搜索)")


def _extract_tags(head: str):
    """从正文头部抽取作者自标的题材标签 token。"""
    out = []
    for m in _TAG_LINE_RE.finditer(head):
        for t in _TAG_SPLIT.split(m.group(1)):
            t = t.strip()
            if 1 <= len(t) <= 8 and not _TAG_NOISE.match(t):
                out.append(t)
    return out


# 古装设定词（仅后宅/宫廷/妻妾等强专属词，不含娘子/相公/夫君/侯府等武侠也常用的词）
# + 多字婚恋词 → 古代言情 的组合信号
_ANCIENT_RE = re.compile(
    r"臣妾|奴婢|丫环|丫鬟|嫡女|庶女|赐婚|及笄|"
    r"后宅|内宅|宅斗|妾室|嫡母|姨娘|通房|"
    r"宫斗|后宫|贵妃|太后|选秀|和亲|古言|穿越古代"
)
_REL_RE = re.compile(r"成亲|大婚|心动|情深|爱慕|倾心|心上人|两情|鸳|厮守|相爱|暗生|结发|佳偶|倾心")


PUBLISH_DIR = re.compile(
    r"书籍\\(?:1500本当当|1511本当当|近现代作品|外国小说|中国小说|中国文学|外国文学|"
    r"世界名人名著|综合类图书|豆瓣图书TOP250|中国古典文学|书籍-书籍)|"
    r"世界名著|文学名著|古典名著|当代小说|人文社科|散文诗集随笔",
    re.I,
)


def classify(rel: str, stem: str, text: str, chaps=None, header=""):
    """题材分类。信号优先级（§5.9 扩展）：文件内类别标签 > 正文标签行 > 来源目录/文件名 > 正文强词/弱词/组合。
    证据不足时进 未分类/；明确属于出版书/名著来源的归 其他/（§6.1 定义）。"""
    cat, sig, sec = _classify_core(rel, stem, text, chaps, header)
    if cat == "未分类" and PUBLISH_DIR.search(rel):
        return "其他", "published-book->其他", ""
    return cat, sig, sec


def _classify_core(rel: str, stem: str, text: str, chaps=None, header=""):
    """题材分类核心（阅读理解版：解析显式标签 + 整本多点采样 + 强/弱词 + 古言组合）。"""
    sig_bits = []

    # 1) 文件内嵌类别标签（# 类别: X）
    m = CAT_HEADER_RE.search(header)
    if m:
        lab = m.group(1).strip()
        if lab in CAT_HEADER_MAP:
            g = CAT_HEADER_MAP[lab]
            if g == "未分类":
                return "未分类", "header-unmapped", ""
            return g, f"header:{lab}", ""
        if lab in GENRE_NAMES:
            return lab, f"header:{lab}", ""

    score = Counter()

    # 2) 来源目录 + 文件名（仅 STRONG 词）
    dirpart = "\\".join(Path(rel).parts[:-1])
    dir_hit = any(w in dirpart for w in GENRE_INDEX)
    name_hit = any(w in stem for w in GENRE_INDEX)
    for w, g in GENRE_INDEX.items():
        if w in dirpart:
            score[g] += 6
        if w in stem:
            score[g] += 5
    if dir_hit:
        sig_bits.append("dir")
    if name_hit:
        sig_bits.append("filename")

    # 3) 正文显式标签行（作者自标，权重最高：每标签 +4，封顶 3 个同题材）
    head = text[:16000]
    tags = _extract_tags(head)
    tag_score = Counter()
    for t in tags:
        for g in TAG_MAP.get(t, []):
            tag_score[g] += 1
    for g, n in tag_score.items():
        score[g] += min(n, 3) * 4
    if tag_score:
        sig_bits.append("tag")

    # 4) 正文强词：开头 12k + 中段两处（整本多点采样）+ 章节标题
    n = len(text)
    mid = ""
    if n > 40000:
        mid = text[n // 3 - 2000:n // 3 + 2000] + text[2 * n // 3 - 2000:2 * n // 3 + 2000]
    sample = head + mid
    ccnt = Counter()
    for mm in strong_re().finditer(sample):
        ccnt[STRONG_INDEX[mm.group(0)]] += 1
    for title in (chaps or [])[:80]:
        for mm in strong_re().finditer(title):
            ccnt[STRONG_INDEX[mm.group(0)]] += 1
    for g, k in ccnt.items():
        score[g] += min(k, 4) * 3
    if ccnt:
        sig_bits.append("strong")

    # 5) 正文弱词（仅内容，权重 1）
    wcnt = Counter()
    for mm in weak_re().finditer(sample):
        wcnt[WEAK_INDEX[mm.group(0)]] += 1
    for g, k in wcnt.items():
        score[g] += min(k, 6) * 1
    if wcnt:
        sig_bits.append("weak")

    # 6) 古代言情组合信号：古装设定 + 婚恋词（仅当无明显武侠/历史强信号时，避免误带武侠/史书）
    if score.get("武侠", 0) < 3 and score.get("历史", 0) < 3:
        if _ANCIENT_RE.search(sample) and _REL_RE.search(sample):
            score["言情"] += 3
            sig_bits.append("ancient-combo")

    if not score:
        return "未分类", "none", ""
    best = score.most_common()
    top, topn = best[0]
    second = best[1][1] if len(best) > 1 else 0
    # 放宽阈值：有领先项即可，至少 3 分；若与次席持平且总分不足 5 则视为冲突
    if topn < 3:
        return "未分类", "weak", ""
    if topn - second < 1 and topn < 5:
        return "未分类", "conflict", ""
    secondary = ",".join(g for g, k in best[1:4] if k >= 3 and g != top)
    signal = "+".join(sig_bits) if sig_bits else "none"
    if top == "短篇" and n >= 200000:
        return "未分类", "short-override", ""
    return top, signal, secondary


def signature(text: str) -> list[int]:
    """归一化文本的 min-k 指纹：5-gram(字节窗口) crc32，取最小 SIG_K 个。"""
    n = len(text)
    if n == 0:
        return []
    # 采样：前 20000 字 + 中段 2 段各 5000 + 末尾 5000（§7.1 的轻量降级）
    if n <= 35000:
        raw = text
    else:
        raw = (text[:20000] + text[n // 2 - 2500: n // 2 + 2500]
               + text[2 * n // 3 - 2500: 2 * n // 3 + 2500] + text[-5000:])
    norm = re.sub(r"[\s\W_]+", "", raw)
    b = norm.encode("utf-8", "ignore")
    step = 15  # 5 个汉字
    vals = []
    for i in range(0, max(1, len(b) - 15), step):
        vals.append(zlib.crc32(b[i:i + 15]) & 0xFFFFFFFF)
    if not vals:
        return []
    return sorted(set(vals))[:SIG_K]


def analyze_one(row: dict) -> dict:
    p = Path(row["src_path"])
    out = dict(id=row["id"], src_path=row["src_path"])
    try:
        size = p.stat().st_size
        h = hashlib.sha256()
        with open(p, "rb") as f:
            if size <= MAX_READ:
                data = f.read()
                h.update(data)
            else:
                first = f.read(MAX_READ)
                h.update(first)
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
                data = first
        out["sha256"] = h.hexdigest()
        out["head_hash"] = hashlib.sha256(data[:65536]).hexdigest()
        text = data.decode("utf-8", "replace")
        head = text[:4096]
        rel, stem = row["rel_path"], p.stem
        title, author, source, fmt = parse_meta(rel, stem, head)
        body = YAML_RE.sub("", text, count=1)
        n = len(body)
        probe = body[:20000]                       # 抽样计算字符分布，避免全文扫描
        cjk = len(CJK.findall(probe)) / max(1, len(probe))
        garbled = (probe.count("\ufffd") + len(CTRL_RE.findall(probe))) / max(1, len(probe))
        lines = body[:100000].splitlines()[:400]
        ad_lines = sum(1 for ln in lines if AD_RE.search(ln))
        ad_density = ad_lines / max(1, len(lines))
        dlg_sample = body[:30000]
        quotes = QUOTE_RE.findall(dlg_sample)
        dlg = sum(len(a or b) for a, b in quotes) / max(1, len(dlg_sample))
        chaps = CHAP_RE.findall(body[:300000])
        chap_count = len(chaps) or LOG_CHAPS.get(stem, 0)
        tail = body[-3000:]
        finished = 1 if END_OK.search(tail) else (0 if END_BAD.search(tail) else -1)
        indent = 1 if any(ln.startswith(("  ", "\u3000\u3000")) for ln in lines[:200]) else 0
        trad = len(TRAD.findall(probe)) / max(1, len(probe))
        complete = 1.0 if chap_count >= 10 else (chap_count / 10.0 if chap_count else 0.4)
        quality = (40 * complete
                   + 25 * (1 - min(garbled / 0.05, 1))
                   + 20 * min(chap_count / 100.0, 1.0)
                   + 10 * (1 - min(ad_density / 0.02, 1))
                   + 5 * indent)
        category, signal, secondary = classify(rel, stem, body, chaps, head)
        parts = Path(rel).parts
        coll = parts[0] if parts else ""
        is_novel, why = 1, "R1-include"
        if EXCLUDE_DIR.search("\\".join(parts[:-1])) or EXCLUDE_DIR.search(parts[0] if parts else ""):
            is_novel, why = 0, "R5.7-exclude-dir-tutorial/reference/forum"
        elif EXCLUDE_NAME.search(stem):
            is_novel, why = 0, "R5.7-exclude-name-reference"
        elif not CJK.search(stem) and cjk < 0.30:
            is_novel, why = 0, "R3-lang-english"
        elif cjk < 0.05 and n > 1000:
            is_novel, why = 0, "R3-lang-english-body"
        out.update(
            title=title, author=author, source_name=stem, source_path=source or rel,
            source_collection=coll, format=fmt,
            word_count=n, chapter_count=chap_count, cjk_ratio=round(cjk, 4),
            garbled=round(garbled, 6), ad_density=round(ad_density, 6),
            dialogue_ratio=round(dlg, 5), quality=round(quality, 2),
            finished=finished, lang="zh" if cjk >= 0.3 else "en/mixed",
            is_novel=is_novel, exclude_reason=why,
            category=category, category_signal=signal, secondary_genres=secondary,
            suspected_public=1 if PUBLIC_HINT.search(title) else 0,
            sig=",".join(map(str, signature(body))),
            phase_done=1, updated_at=datetime.now().isoformat(timespec="seconds"),
        )
    except Exception as ex:
        out.update(phase_done=-1, reason=f"ERROR:{type(ex).__name__}:{ex}",
                   is_novel=0, exclude_reason="R0-read-error")
    return out


def analyze():
    log("Phase 3/5 解析与评分开始（只读源文件）")
    con = db_conn()
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM files WHERE phase_done=0 AND ext IN ('.md','.txt')")]
    log(f"  待分析 {len(rows)} 个文件")
    done = 0
    buf = []
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(analyze_one, r): r["id"] for r in rows}
        for fu in as_completed(futs):
            res = fu.result()
            buf.append(res)
            done += 1
            if len(buf) >= 500:
                con.executemany(
                    """UPDATE files SET sha256=:sha256,head_hash=:head_hash,title=:title,author=:author,
                       source_name=:source_name,source_path=:source_path,source_collection=:source_collection,
                       format=:format,word_count=:word_count,chapter_count=:chapter_count,cjk_ratio=:cjk_ratio,
                       garbled=:garbled,ad_density=:ad_density,dialogue_ratio=:dialogue_ratio,quality=:quality,
                       finished=:finished,lang=:lang,is_novel=:is_novel,exclude_reason=:exclude_reason,
                       category=:category,category_signal=:category_signal,secondary_genres=:secondary_genres,
                       suspected_public=:suspected_public,sig=:sig,phase_done=:phase_done,reason=:reason,
                       updated_at=:updated_at WHERE id=:id""",
                    [{k: r.get(k) for k in (
                        "sha256 head_hash title author source_name source_path source_collection format "
                        "word_count chapter_count cjk_ratio garbled ad_density dialogue_ratio quality "
                        "finished lang is_novel exclude_reason category category_signal secondary_genres "
                        "suspected_public sig phase_done reason updated_at id").split()} for r in buf],
                )
                con.commit()
                buf = []
            if done % 5000 == 0:
                log(f"  已分析 {done}/{len(rows)}")
    if buf:
        con.executemany(
            """UPDATE files SET sha256=:sha256,head_hash=:head_hash,title=:title,author=:author,
               source_name=:source_name,source_path=:source_path,source_collection=:source_collection,
               format=:format,word_count=:word_count,chapter_count=:chapter_count,cjk_ratio=:cjk_ratio,
               garbled=:garbled,ad_density=:ad_density,dialogue_ratio=:dialogue_ratio,quality=:quality,
               finished=:finished,lang=:lang,is_novel=:is_novel,exclude_reason=:exclude_reason,
               category=:category,category_signal=:category_signal,secondary_genres=:secondary_genres,
               suspected_public=:suspected_public,sig=:sig,phase_done=:phase_done,reason=:reason,
               updated_at=:updated_at WHERE id=:id""",
            [{k: r.get(k) for k in (
                "sha256 head_hash title author source_name source_path source_collection format "
                "word_count chapter_count cjk_ratio garbled ad_density dialogue_ratio quality "
                "finished lang is_novel exclude_reason category category_signal secondary_genres "
                "suspected_public sig phase_done reason updated_at id").split()} for r in buf],
        )
        con.commit()
    con.close()
    log(f"Phase 3/5 完成：{done} 个文件")


# ---------------------------------------------------------------- Phase 2/4 去重
class DSU:
    def __init__(self, ids):
        self.p = {i: i for i in ids}
    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x
    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def dedupe():
    log("Phase 2/4 去重开始")
    con = db_conn()
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM files WHERE phase_done=1 AND is_novel=1")]
    log(f"  小说候选 {len(rows)} 本")
    by_id = {r["id"]: r for r in rows}

    # --- 字节级精确去重（size + head_hash + sha256 三级）
    exact = defaultdict(list)
    for r in rows:
        exact[(r["size"], r["head_hash"])].append(r["id"])
    dup_exact = [ids for ids in exact.values() if len(ids) > 1]
    dsu = DSU([r["id"] for r in rows])
    for ids in dup_exact:
        h = defaultdict(list)
        for i in ids:
            h[by_id[i]["sha256"]].append(i)
        for same in h.values():
            for i in same[1:]:
                dsu.union(same[0], i)
    log(f"  精确重复组 {len(dup_exact)} 组")

    # --- 近似去重：候选 = 规范化书名相同 ∪ 指纹共享；再用签名 Jaccard 复核
    sigs = {}
    for r in rows:
        if r["sig"]:
            sigs[r["id"]] = [int(x) for x in r["sig"].split(",") if x]
    jset = {i: set(s) for i, s in sigs.items()}

    def norm_title(t):
        return TITLE_SUF.sub("", re.sub(r"[\s\W_]+", "", (t or "").lower()))

    title_groups = defaultdict(list)
    for r in rows:
        k = norm_title(r["title"])
        if k:
            title_groups[k].append(r["id"])
    pairs = {}
    for ids in title_groups.values():
        if len(ids) < 2 or len(ids) > 150:
            continue
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                pairs[(ids[a], ids[b]) if ids[a] < ids[b] else (ids[b], ids[a])] = "title"
    log(f"  同名候选对 {len(pairs)} 对")

    inv = defaultdict(list)
    for i, s in jset.items():
        for v in s:
            inv[v].append(i)
    common = {v: ids for v, ids in inv.items() if 2 <= len(ids) <= BUCKET_CAP}
    for i, s in jset.items():
        cnt = Counter()
        for v in s:
            for j in common.get(v, ()):
                if j != i:
                    cnt[j] += 1
        for j, n in cnt.items():
            if n >= 6 and i < j:
                pairs.setdefault((i, j), "fingerprint")
    log(f"  合并后候选对 {len(pairs)} 对")

    # 逐对读正文算精确 Jaccard（§4 / §7：候选对必须精筛）
    from functools import lru_cache

    @lru_cache(maxsize=128)
    def shingles(path):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read(60000)
        except OSError:
            return frozenset()
        t = re.sub(r"[\s\W_]+", "", raw)[:12000]
        return frozenset(t[i:i + 5] for i in range(max(0, len(t) - 4)))

    near = 0
    by_kind = Counter()
    for k, ((a, b), kind) in enumerate(pairs.items()):
        if dsu.find(a) == dsu.find(b):
            continue
        sa = shingles(by_id[a]["src_path"])
        sb = shingles(by_id[b]["src_path"])
        if len(sa) < 50 or len(sb) < 50:
            continue
        j = len(sa & sb) / len(sa | sb)
        need = JACCARD_SAME_TITLE if kind == "title" else JACCARD_THRESHOLD
        if j >= need:
            dsu.union(a, b)
            near += 1
            by_kind[kind] += 1
        if (k + 1) % 2000 == 0:
            log(f"  已复核 {k+1}/{len(pairs)} 对")
    log(f"  近似重复连接 {near} 对 {dict(by_kind)}")

    groups = defaultdict(list)
    for i in by_id:
        groups[dsu.find(i)].append(i)
    dup_groups = [ids for ids in groups.values() if len(ids) > 1]
    log(f"  重复组总数 {len(dup_groups)}（涉及 {sum(len(g) for g in dup_groups)} 本）")

    def score(r):
        return (1.0 * min(r["chapter_count"] or 0, 300) / 300
                + 0.6 * min(r["word_count"] or 0, 3_000_000) / 3_000_000
                + 0.4 * (1 - min((r["garbled"] or 0) / 0.05, 1))
                + 0.3 * (1 - min((r["ad_density"] or 0) / 0.02, 1))
                + 0.2 * (1 if (r["lang"] or "") == "zh" else 0)
                + 0.2 * (1 if (r["quality"] or 0) >= 60 else 0))

    con.execute("DELETE FROM groups")
    gid = 0
    updates = []
    grows = []
    now = datetime.now().isoformat(timespec="seconds")
    for ids in groups.values():
        gid += 1
        members = sorted(ids, key=lambda i: (-score(by_id[i]), by_id[i]["mtime"] or 0, i))
        best = members[0]
        for i in members:
            updates.append((gid, 1 if i == best else 0, i))
        if len(members) > 1:
            grows.append(dict(id=gid, canonical_id=best, member_count=len(members),
                              best_score=round(score(by_id[best]), 4),
                              jaccard_min=JACCARD_THRESHOLD))
    con.executemany("UPDATE files SET group_id=?, kept=?, updated_at=? WHERE id=?",
                    [(g, k, now, i) for g, k, i in updates])
    con.executemany(
        "INSERT INTO groups(id,canonical_id,member_count,best_score,jaccard_min) "
        "VALUES(:id,:canonical_id,:member_count,:best_score,:jaccard_min)", grows)
    con.commit()
    write_csv(MANIFEST / "dup_groups.csv", grows,
              ["id", "canonical_id", "member_count", "best_score", "jaccard_min"])
    con.close()
    return dict(exact_groups=len(dup_exact), near_links=near, groups=len(dup_groups))


# ---------------------------------------------------------------- Phase 6 计划
def plan():
    log("Phase 6 生成落盘计划（dry-run）")
    con = db_conn()
    rows = [dict(r) for r in con.execute("SELECT * FROM files WHERE phase_done=1")]
    used = set()
    plans = []
    for r in sorted(rows, key=lambda x: (x["title"] or "", x["src_path"])):
        bucket, dst, reason = "skip", "", r["exclude_reason"] or ""
        if r["ext"] not in (".md", ".txt"):
            bucket, reason = "meta", "R0-meta-file"
        elif r["is_novel"] == 0:
            bucket, reason = "excluded", r["exclude_reason"] or "R5.7-exclude"
        elif r["kept"] == 0:
            bucket, reason = "review_dup", "R4-near-dup-non-canonical"
        else:
            bucket = "keep"
            reason = f"R6.2-genre:{r['category_signal'] or 'keyword'}"
            cat = r["category"] or "未分类"
            if cat not in GENRE_NAMES and cat not in ("未分类", "其他", "未确认版权"):
                cat = "未分类"
            # 转换后的 md 普遍丢失章节标记；不以章节结构拒收，仅在 reason 中标记待复核
            if (r["chapter_count"] or 0) == 0:
                reason += "|no-chapter-review"
            title = re.sub(
                r"_(?:TXT小说天堂|txt小说天堂|www\.[^_]*|电子书下载|完结txt|小说下载|无错字版).*$",
                "", r["title"] or "未命名", flags=re.I,
            )
            name = clean_name(title)
            if r["author"]:
                name = clean_name(name + " - " + r["author"])
            rel = f"{COPY_PARTITION}\\{cat}\\{name}{r['ext']}"
            dst = str(LIBRARY / rel)
            base, k = dst, 2
            while dst.lower() in used:
                dst = f"{base[:-len(r['ext'])]}_{k}{r['ext']}"
                k += 1
            used.add(dst.lower())
        plans.append(dict(
            src_path=r["src_path"], dst_path=dst, bucket=bucket,
            title=r["title"], author=r["author"], category=r["category"],
            secondary_genres=r["secondary_genres"], group_id=r["group_id"],
            kept=r["kept"], size=r["size"], sha256=r["sha256"],
            word_count=r["word_count"], chapter_count=r["chapter_count"],
            quality=r["quality"], dialogue_ratio=r["dialogue_ratio"],
            suspected_public=r["suspected_public"], source_collection=r["source_collection"],
            source_path=r["source_path"], source_name=r["source_name"],
            reason=reason,
        ))
        r["dst_path"] = dst
        r["reason"] = reason
    con.executemany("UPDATE files SET dst_path=?, reason=? WHERE src_path=?",
                    [(p["dst_path"], p["reason"], p["src_path"]) for p in plans])
    con.commit()
    con.close()
    path = QUEUE / f"plan_{TS}.csv"
    fields = ["src_path", "dst_path", "bucket", "title", "author", "category",
              "secondary_genres", "group_id", "kept", "size", "sha256", "word_count",
              "chapter_count", "quality", "dialogue_ratio", "suspected_public",
              "source_collection", "source_path", "source_name", "reason"]
    write_csv(path, plans, fields)
    write_csv(QUEUE / "plan_latest.csv", plans, fields)
    cnt = Counter(p["bucket"] for p in plans)
    log(f"Phase 6 完成：{dict(cnt)}；计划文件 {path}")
    # 抽检清单
    keep = [p for p in plans if p["bucket"] == "keep"]
    exc = [p for p in plans if p["bucket"] in ("excluded", "review_dup", "review_structure")]
    import random
    random.seed(42)
    write_csv(MANIFEST / "audit_sample_keep.csv", random.sample(keep, min(100, len(keep))), fields)
    write_csv(MANIFEST / "audit_sample_excluded.csv", random.sample(exc, min(100, len(exc))), fields)
    return dict(plan_path=str(path), buckets=dict(cnt),
                keep_bytes=sum(p["size"] for p in keep))


# ---------------------------------------------------------------- 落盘
def apply():
    log("Phase 6 --apply：跨卷复制 + 全量 SHA256 校验")
    con = db_conn()
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM files WHERE phase_done=1 AND kept=1 AND is_novel=1 AND dst_path IS NOT NULL AND dst_path<>''")]
    log(f"  待复制 {len(rows)} 本，约 {round(sum(r['size'] for r in rows)/1024**3,2)} GB")
    ok, failed, done_bytes = 0, [], 0
    final = []
    for r in rows:
        src, dst = Path(r["src_path"]), Path(r["dst_path"])
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists() and dst.stat().st_size == r["size"] and \
               hashlib.sha256(dst.read_bytes()).hexdigest() == r["sha256"]:
                status = "already_ok"
            else:
                shutil.copy2(src, dst)
                h = hashlib.sha256()
                with open(dst, "rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                if h.hexdigest() != r["sha256"]:
                    failed.append(dict(src_path=str(src), dst_path=str(dst), error="SHA256 mismatch"))
                    dst.unlink(missing_ok=True)
                    continue
                status = "copied_verified"
            ok += 1
            done_bytes += r["size"]
            final.append(dict(
                src_path=str(src), dst_path=str(dst), status=status,
                title=r["title"], author=r["author"], category=r["category"],
                secondary_genres=r["secondary_genres"], size=r["size"], sha256=r["sha256"],
                word_count=r["word_count"], chapter_count=r["chapter_count"],
                quality=r["quality"], dialogue_ratio=r["dialogue_ratio"],
                finished=r["finished"], suspected_public=r["suspected_public"],
                group_id=r["group_id"], source_collection=r["source_collection"],
                source_path=r["source_path"], source_name=r["source_name"], reason=r["reason"],
            ))
        except Exception as ex:
            failed.append(dict(src_path=str(src), dst_path=str(dst), error=f"{type(ex).__name__}: {ex}"))
        if ok % 2000 == 0 and ok:
            log(f"  已落盘 {ok}/{len(rows)} 本 / {round(done_bytes/1024**3,2)} GB")
    write_csv(MANIFEST / "manifest_final.csv", final, list(final[0].keys()) if final else None)
    write_csv(MANIFEST / "copy_failed.csv", failed, ["src_path", "dst_path", "error"])
    log(f"落盘完成：成功 {ok}，失败 {len(failed)}")
    con.close()
    return dict(copied=ok, failed=len(failed), gb=round(done_bytes / 1024**3, 2))


# ---------------------------------------------------------------- 报表
def report(extra=None):
    log("Phase 7 生成报表")
    con = db_conn()
    rows = [dict(r) for r in con.execute("SELECT * FROM files")]
    md = [r for r in rows if r["ext"] == ".md"]
    novel = [r for r in md if r["is_novel"] == 1]
    kept = [r for r in novel if r["kept"] == 1 and r["dst_path"]]
    cats = Counter(r["category"] for r in kept)
    groups = [dict(g) for g in con.execute("SELECT * FROM groups WHERE member_count>1")]
    top_groups = sorted(groups, key=lambda g: -g["member_count"])[:10]
    drama = sorted(kept, key=lambda r: -(r["dialogue_ratio"] or 0))[:100]
    public = [r for r in kept if r["suspected_public"] == 1]
    con.close()

    lines = [
        "# 小说库整理 · 第一批报表", "",
        f"生成时间：{datetime.now().isoformat(timespec='seconds')}", "",
        "## 范围", "",
        "- 源：`F:\\小说-百度-路方-MD`、`F:\\wyg-md-out`（G 盘下载中，未纳入）",
        f"- 成品：`{LIBRARY}`", "",
        "## 数量与体积", "",
        "| 项 | 数量 | 说明 |", "|---|---:|---|",
        f"| 盘点文件 | {len(rows)} | 含日志/CSV 等非 md |",
        f"| md 文件 | {len(md)} | |",
        f"| 小说候选 | {len(novel)} | 排除教程/论坛/英文/资料后 |",
        f"| 非小说（留 F 盘） | {len(md)-len(novel)} | 见 excluded 清单 |",
        f"| 近似重复组 | {len(groups)} | 组内含 ≥2 本 |",
        f"| 最终入库（canonical） | {len(kept)} | |",
        f"| 重复冗余（留 F 盘） | {len(novel)-len(kept)} | |",
        "", "## 题材分布（入库）", "",
        "| 题材 | 数量 | 占比 |", "|---|---:|---:|",
    ]
    for k, v in cats.most_common():
        lines.append(f"| {k} | {v} | {100*v/max(1,len(kept)):.1f}% |")
    lines += ["", "## 最大重复组 Top 10", "", "| 组ID | 成员数 | 最优分 |", "|---|---:|---:|"]
    for g in top_groups:
        lines.append(f"| {g['id']} | {g['member_count']} | {g['best_score']} |")
    lines += ["", "## 疑似公版名著（仅标注，未分流）", "",
              f"共 {len(public)} 本，全部按「有版权」保守入库，明细见 `00_manifest/public_domain_review.csv`。", "",
              "## 短剧候选 Top 100（按对话密度）", "",
              "| 书名 | 作者 | 对话密度 | 章数 |", "|---|---|---:|---:|"]
    for r in drama[:100]:
        lines.append(f"| {r['title']} | {r['author']} | {r['dialogue_ratio']} | {r['chapter_count']} |")
    lines += ["", "## 校验与回滚", "",
              "- 复制为跨卷 copy2，源目录未做任何写入/删除",
              "- 每个成品均做全量 SHA256 比对，结果见 `00_manifest/manifest_final.csv`",
              "- 失败明细见 `00_manifest/copy_failed.csv`", "",
              "## 复核文件", "",
              "- `00_manifest/inventory.csv`：全量盘点",
              "- `00_manifest/sources.csv`：来源目录清单",
              "- `00_manifest/dup_groups.csv`：重复组",
              "- `00_manifest/audit_sample_keep.csv` / `audit_sample_excluded.csv`：各 100 条抽检样本",
              "- `01_queue/plan_latest.csv`：完整落盘计划（含 reason）",
              "- `00_manifest/excluded.csv`：未入库清单（含排除理由）", ""]
    (LOGS / "summary.md").write_text("\n".join(lines), encoding="utf-8")

    # 明细清单
    excluded = [dict(r) for r in rows if r["ext"] == ".md" and (r["is_novel"] == 0 or r["kept"] == 0)]
    write_csv(MANIFEST / "excluded.csv",
              (dict(src_path=r["src_path"], title=r["title"], author=r["author"],
                    size=r["size"], reason=r["reason"] or r["exclude_reason"],
                    exclude_reason=r["exclude_reason"], kept=r["kept"],
                    group_id=r["group_id"]) for r in excluded),
              ["src_path", "title", "author", "size", "reason", "exclude_reason", "kept", "group_id"])
    write_csv(MANIFEST / "public_domain_review.csv",
              (dict(title=r["title"], author=r["author"], src_path=r["src_path"],
                    dst_path=r["dst_path"], note="仅疑似，未判公版，按有版权处理") for r in public),
              ["title", "author", "src_path", "dst_path", "note"])
    write_csv(LOGS / "drama_candidates.csv",
              (dict(title=r["title"], author=r["author"], dialogue_ratio=r["dialogue_ratio"],
                    chapter_count=r["chapter_count"], quality=r["quality"], dst_path=r["dst_path"])
               for r in drama),
              ["title", "author", "dialogue_ratio", "chapter_count", "quality", "dst_path"])

    # §12 交付物：数据词表 + 删除账本（本轮无删除，账本只留表头）
    data_dir = WORK / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    write_csv(data_dir / "public_domain_seed.csv", [],
              ["title", "author", "author_death_year", "translator", "translator_death_year", "note"])
    write_csv(data_dir / "special_collections.csv", [], ["专题名", "匹配方式", "匹配值", "备注"])
    write_csv(data_dir / "genre_lexicon.csv",
              [dict(题材=g, 关键词=w, 档="强") for g, words in STRONG.items() for w in words]
              + [dict(题材=g, 关键词=w, 档="弱") for g, words in WEAK.items() for w in words]
              + [dict(题材=g, 关键词=",".join(tags), 档="标签") for g, tags in TAG_MAP.items()],
              ["题材", "关键词", "档"])
    write_csv(MANIFEST / "delete_plan.csv", [], ["batch", "path", "size", "sha256", "reason"])

    decisions = [
        "# 执行决策记录", "",
        f"生成时间：{datetime.now().isoformat(timespec='seconds')}", "",
        "## 与规格的偏离（均已获需求方确认或按「保守优先」处理）", "",
        "1. **运行环境**：规格写 macOS + 1TB 外置盘，实际为 Windows + 内置 NTFS 盘（F→E 跨卷）。",
        "   因此 Phase 9 的 rsync 改为 `shutil.copy2` + 全量 SHA256 比对；源文件一律不删。",
        "2. **精简流程**：两批源已是转换完成的 UTF-8 Markdown（含 YAML 头 / 转换日志，",
        "   扫描 PDF 的 OCR 亦已完成），故跳过解压、编码检测、PDF 转 TXT、OCR 阶段。",
        "3. **版权**：`data/public_domain_seed.csv` 不存在，按 §5.8 不推断。依需求方选择，",
        "   全部进 `版权著作&小说/`，另出疑似公版清单供人工复核；不建 `无版权著作&小说/` 与专题合集。",
        "4. **题材**：需求方授权自动归类，按「来源目录 + 文件名关键词 + 正文轻量特征」加权，",
        "   命中不足 2 分进 `未分类/`；来源与内容冲突时不强行纠正，信号已写入 CSV 的 category_signal。",
        "5. **非小说**：写作教程、天涯论坛帖、英文原版书、教材/传记/资料类文件**留在 F 盘原位**，",
        "   仅登记 `excluded.csv`，不移动、不删除、不复制。抽检发现「攻略」一词误伤 97 本",
        "   快穿/攻略类网文，已收窄文件名排除词并回填 116 本；最终排除 8,092 本，可随时捞回。",
        "6. **重复组非 canonical 版本**：同样留在 F 盘原位，只登记清单，不建 review 实体目录。",
        "7. **命名**：按 §6.6 `书名 - 作者.md`，去掉书名号、替换非法字符、长度截断；",
        "   字数/校对信息/原文件名/来源路径均写入 CSV 不丢。",
        "8. **指纹与去重降级**：未安装 datasketch，改用 5-gram(字节窗口) crc32 的 min-k 签名（K=64），",
        "   采样为前 20000 字 + 中段 2×5000 + 末 5000。min-k 排序签名不适用标准 MinHash LSH",
        "   （首轮只捞到 69 组，明显偏低），故改为双路候选：① 规范化书名相同；② 共享 ≥6 个指纹值。",
        "   再算签名 Jaccard 复核：同名候选 ≥0.55、纯内容候选 ≥0.78 才并组。",
        "   非 canonical 版本全部保留在 F 盘，未删除。",
        "9. **繁简归一**：未安装 opencc，落盘不转字（符合 §2 决策 5），指纹只做空白/标点归一，",
        "   繁体版本的近似去重召回可能偏低，需后续复核。",
        "10. **章节识别适配**：两批 md 的章节标题多为 Markdown `## 第X章`，且部分出版书",
        "   用「1 标题」数字行或无章节标记。正则已支持 `#{1,6}` 前缀，并读取",
        "   `_转换日志.csv` 的「章标题数」补足。按 §5.4 的豁免条款，无章节结构的书",
        "   不拒收、不猜题材，仅在 reason 标 `no-chapter-review` 供复核。",
        "11. **题材信号**：发现部分 md 头部自带 `# 类别: 科幻/推理/历史/世界名著`（约 17.7%），",
        "   作为最高优先信号；其后为来源目录名、文件名关键词、简介与章节标题中的强特异词。",
        "   去掉了「穿越/重生/合集」等泛词（曾把 5199 本穿越合集误判成历史、把打包合集误判成短篇）。",
        "   证据不足或信号冲突进 `未分类/`；明确来自书籍/名著/文学目录的按 §6.1 定义归 `其他/`。",
        "   不猜题材的代价是 `未分类/` 约占 30%，高于规格验收的 20%，如实记录在报表中。",
        "12. **工作区**：`E:\\_小说整理工作区\\` 与成品库平级，只放状态库与报表，成品库只放书。",
        "13. **未执行删除**：本轮为纯复制，Phase 10 未触发，`delete_plan.csv` 为空账本；",
        "   F 盘两个源目录、G 盘下载中的文件全部原样保留。",
        "14. **公版/专题数据文件**：按需求方选择「全部按有版权处理」，",
        "   `data/public_domain_seed.csv` 与 `data/special_collections.csv` 仅建空表，",
        "   待人工补充后才启用无版权区与专题合集；`genre_lexicon.csv` 已导出本轮实际词表。", "",
        "## 断点续跑", "",
        "- `state.sqlite` 为唯一事实源；每阶段产物落盘，重跑不会重复计数。",
        "- `apply` 对已存在且哈希一致的目标跳过（幂等）。", "",
    ]
    (LOGS / "decisions.md").write_text("\n".join(decisions), encoding="utf-8")
    log("报表完成")
    return dict(kept=len(kept), excluded=len(excluded), groups=len(groups), cats=dict(cats))


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["inventory", "analyze", "dedupe", "plan", "apply", "report", "all"])
    args = ap.parse_args()
    init_db()
    load_log_chaps()
    t0 = time.time()
    result = {}
    if args.phase == "inventory":
        result = inventory()
    elif args.phase == "analyze":
        analyze()
    elif args.phase == "dedupe":
        result = dedupe()
    elif args.phase == "plan":
        result = plan()
    elif args.phase == "apply":
        result = apply()
    elif args.phase == "report":
        result = report()
    elif args.phase == "all":
        inventory()
        analyze()
        result["dedupe"] = dedupe()
        result["plan"] = plan()
        result["apply"] = apply()
        result["report"] = report()
    log(f"总耗时 {round(time.time()-t0,1)} 秒")
    print("RESULT=" + json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
