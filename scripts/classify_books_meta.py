# -*- coding: utf-8 -*-
"""出版书归位：读电子书元数据 + 内容特征，把 2,851 本非 txt 书籍分到 7 大类。

为什么不能只靠正文：实测「版权页 + 几个西方译名」在任何一本出版书里都有，
纯内容规则会把中国作者的职场书（《沟通圣经》《万万没想到》）也判成外国文学。
epub/azw3/mobi 里带 dc:creator、dc:publisher，这是作者自己填的，比词频可靠得多。

两段式，都可续跑
  meta   : 抽元数据 -> 00_manifest/g1_book_meta.csv
  apply  : 判定并把 g1_plan.csv 里这些行的 cat/conf/bucket 改写掉
"""
import csv
import io
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import classify_pub_books as cb          # 出版书词表与内容判据
import classify_novel as web             # 网文九类分类器

WEB_CATS = {"玄幻奇幻", "仙侠武侠", "都市青春", "历史军事", "科幻灵异悬疑",
            "言情宫斗", "耽美", "同人衍生", "竞技"}
# 文件名里带这些的，基本可以确定是网络小说（盗版站的命名习惯）
WEB_MARK = re.compile(r"校对版|精校版|全本|完结|番外|晋江|起点|潇湘|红袖|番茄小说|"
                      r"飞卢|纵横|书旗|云起|17K|言情小说吧|txt下载")

# 社科/经管关键词出现在书名里，说明是这本科普/实务书，不是文学
TOOL_TITLE = re.compile(
    r"心理学|经济学|社会学|管理学|人类学|哲学|伦理学|逻辑学|统计学|营销|投资|理财|"
    r"会计|金融|管理|创业|职场|沟通|谈判|领导力|思维|认知|效率|习惯|自律|"
    r"简史|全史|通史|史话|讲义|入门|指南|大全|教程|手册|读本|课|"
    r"科普|科学|物理|化学|生物|数学|天文|地理|医学|健康|养生|健身|饮食|"
    r"教育|学习法|考试|写作|翻译|法律|政治|军事|战争|艺术|设计|摄影|建筑|"
    r"佛|禅|易经|兵法|谋略|国学|诗词|考古|博物")

# 出版类目 -> E 库已有的子目录（用户后续可在子目录内再细分）
SEP = "|"


def pub_bucket(cat, text, meta, stem):
    """出版类目落到具体子目录。子目录名沿用 E 库既有结构，避免两批风格不一致。"""
    if cat == "中国古典文学":
        return "01_中国古典文学/古典小说"
    if cat == "武侠与仙侠":
        return "02_武侠与仙侠/现代武侠"
    if cat == "人物传记与纪实":
        return "03_人物传记与纪实/回忆录与纪实文学"
    if cat == "外国文学经典":
        blob = (meta.get("creator", "") + stem)
        # 注意：不能写成 [日）)] —— 字符类里的 ）/ ) 会匹配任意右括号，
        # 实测把《纳博科夫文集》《冯骥才散文新编》全判成了日本文学。
        if re.search(r"日本|\[日\]|（日）|\(日\)|川端|三岛|太宰|夏目|芥川|村上|东野|"
                     r"渡边淳一|宫部美雪|松本清张|江户川|岛田庄司|京极夏彦|伊坂幸太郎", blob):
            return "04_外国文学经典/日本文学"
        if re.search(r"俄|苏|托尔斯泰|陀思妥耶夫斯基|契诃夫|果戈理|高尔基|普希金|屠格涅夫", blob):
            return "04_外国文学经典/俄国苏俄文学"
        if re.search(r"[美英法德意]|美国|英国|法国|德国|意大利|海明威|福克纳|毛姆|加缪|卡夫卡", blob):
            return "04_外国文学经典/欧美文学"
        return "04_外国文学经典/其他地区文学"
    if cat == "中国现代文学":
        return "05_中国现代文学/现当代名家"
    if cat == "工具书与杂项":
        blob = stem + (meta.get("title") or "")
        if re.search(r"心理|哲学|社会|伦理|宗教|佛|禅", blob):
            return "07_工具书与杂项/哲学心理学社科"
        if re.search(r"经济|金融|管理|营销|投资|理财|会计|商业|创业|职场", blob):
            return "07_工具书与杂项/经管与商业"
        if re.search(r"历史|史话|通史|简史|考古|国学|兵法", blob):
            return "07_工具书与杂项/历史文化"
        if re.search(r"科普|科学|自然|生物|物理|化学|数学|天文|地理|医学|健康", blob):
            return "07_工具书与杂项/科普自然"
        if re.search(r"教育|学习|考试|写作|翻译", blob):
            return "07_工具书与杂项/教育学习"
        if re.search(r"生活|育儿|饮食|健身|养生|旅行", blob):
            return "07_工具书与杂项/生活育儿"
        return "07_工具书与杂项/未分类"
    return "07_工具书与杂项/未分类"

PLAN = r"E:\_小说整理工作区\00_manifest\g1_plan.csv"
META = r"E:\_小说整理工作区\00_manifest\g1_book_meta.csv"
CONV = r"E:\_小说整理工作区\00_manifest\g1_convert_report.csv"
SRC = r"G:\小说合集1"
NET = "06_网络文学"

FOREIGN_NAME = re.compile(r"[\u4e00-\u9fff]{2,5}[·•・][\u4e00-\u9fff]{2,7}")
NATION = re.compile(r"[\[\(（【]\s*(美|英|法|德|俄|苏|日|意|西班牙|爱尔兰|奥地利|波兰|捷克|"
                    r"哥伦比亚|阿根廷|智利|秘鲁|墨西哥|加拿大|澳大利亚|印度|土耳其|希腊|"
                    r"挪威|瑞典|丹麦|荷兰|比利时|葡萄牙|以色列|南非|尼日利亚|埃及|巴西|"
                    r"古巴|瑞士|匈牙利|罗马尼亚|冰岛|芬兰|新西兰|韩国|韩)\s*[\]\)）】]")
FOREIGN_AUTHOR = ["川端康成", "东野圭吾", "村上春树", "太宰治", "三岛由纪夫", "夏目漱石",
                  "芥川龙之介", "渡边淳一", "宫部美雪", "松本清张", "江户川乱步",
                  "岛田庄司", "京极夏彦", "伊坂幸太郎", "谷崎润一郎", "大江健三郎",
                  "安部公房", "吉本芭娜娜", "小川洋子", "石黑一雄", "是枝裕和",
                  "马尔克斯", "博尔赫斯", "卡尔维诺", "昆德拉", "卡夫卡", "加缪",
                  "普鲁斯特", "伍尔夫", "乔伊斯", "海明威", "福克纳", "毛姆",
                  "托尔斯泰", "陀思妥耶夫斯基", "契诃夫", "果戈理", "高尔基",
                  "普希金", "屠格涅夫", "纳博科夫", "奥威尔", "赫胥黎", "罗曼罗兰",
                  "雨果", "巴尔扎克", "福楼拜", "司汤达", "左拉", "莫泊桑", "大仲马",
                  "小仲马", "歌德", "席勒", "里尔克", "黑塞", "托马斯曼", "茨威格",
                  "聂鲁达", "略萨", "科塔萨尔", "波拉尼奥", "帕慕克", "奥兹"]

YILIN = re.compile(r"译林|译文|上海译文|南海出版|人民文学|新经典|读客|博集天卷|中信出版|"
                   r"湖南文艺|江苏文艺|广西师大|三联|商务印书馆|世纪文景|甲骨文|理想国")


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def epub_meta(path):
    from ebooklib import epub
    b = epub.read_epub(path, options={"ignore_ncx": True})

    def gv(k):
        v = b.get_metadata("DC", k)
        return clean(v[0][0]) if v else ""
    return {"title": gv("title"), "creator": gv("creator"),
            "publisher": gv("publisher"), "lang": gv("language")}


def mobi_meta(path):
    """azw3/mobi -> 用 mobi.extract 解出的 epub 读元数据。"""
    import shutil
    import mobi
    td, main = mobi.extract(path)
    try:
        if isinstance(main, str) and main.lower().endswith(".epub") and os.path.exists(main):
            return epub_meta(main)
        return {"title": "", "creator": "", "publisher": "", "lang": ""}
    finally:
        shutil.rmtree(td, ignore_errors=True)


def pdf_meta(path):
    import fitz
    d = fitz.open(path)
    try:
        m = d.metadata or {}
        return {"title": clean(m.get("title", "")), "creator": clean(m.get("author", "")),
                "publisher": clean(m.get("producer", "")), "lang": clean(m.get("subject", ""))}
    finally:
        d.close()


def get_meta(rel, ext):
    p = os.path.join(SRC, rel)
    try:
        if ext == ".epub":
            return epub_meta(p)
        if ext in (".mobi", ".azw3"):
            return mobi_meta(p)
        if ext == ".pdf":
            return pdf_meta(p)
    except Exception as e:
        return {"title": "", "creator": "", "publisher": "", "lang": "", "err": type(e).__name__}
    return {"title": "", "creator": "", "publisher": "", "lang": ""}


def judge(meta, stem, text):
    """返回 (cat, conf, ev)。

    先跑网文分类器：出版书几乎不会命中「境界体系/官方标签/耽美/IP 同人」，
    这几类证据一旦命中，基本就是混在电子书堆里的网络小说（《兵人》《绝世天君》
    这类"校对版全本" epub 就是）。命中不了再走出版书判据。
    """
    wcat, wconf, wev = web.classify_v3(text, stem)
    if wconf in ("stem", "tag", "realm", "danmei", "ip"):
        return wcat, "strong", "web:" + wev
    if wconf == "strong" and WEB_MARK.search(stem):
        return wcat, "strong", "web_mark:" + wev

    cr = meta.get("creator", "")
    pub = meta.get("publisher", "")
    h = {"title": meta.get("title", "")}

    # 1) 武侠（书名/作者）
    for w in cb.WUXIA_AUTHOR:
        if w in stem or w in cr:
            return "武侠与仙侠", "strong", f"author:{w}"
    for w in cb.WUXIA_TITLE:
        if w in stem:
            return "武侠与仙侠", "strong", f"title:{w}"

    # 2) 传记纪实
    for w in cb.BIO:
        if w in stem:
            return "人物传记与纪实", "strong", f"bio:{w}"

    # 3) 中国古典
    for w in cb.CLASSIC:
        if w in stem:
            return "中国古典文学", "strong", f"classic:{w}"

    # 3.5) 书名是社科/经管/科普 -> 工具书（译著也算这类，不算外国文学）
    if TOOL_TITLE.search(stem) or TOOL_TITLE.search(meta.get("title") or ""):
        cat = "工具书与杂项"
        return cat, "strong", "tool_title:" + TOOL_TITLE.search(stem + (meta.get("title") or "")).group(0)

    # 4) 作者身份：带 · 或国籍标注的一律外国文学
    if NATION.search(cr) or NATION.search(stem):
        return "外国文学经典", "strong", "nation_mark"
    if FOREIGN_NAME.search(cr):
        return "外国文学经典", "strong", f"creator:{cr[:14]}"
    # 不带「·」的外国作家名（日/俄/欧美都有），必须先于"2-4 汉字即中国作者"的判断
    for w in FOREIGN_AUTHOR:
        if w in cr or w in stem:
            return "外国文学经典", "strong", f"foreign_author:{w}"
    for w in cb.CN_MODERN:
        if w in cr or w in stem:
            return "中国现代文学", "strong", f"cn_author:{w}"

    # 5) 出版社是译文类
    if YILIN.search(pub) or "译" in pub:
        return "外国文学经典", "strong", f"pub:{pub[:12]}"

    # 6) 书名命中名著表
    for w in cb.FOREIGN_TITLE:
        if w in stem or w in h["title"]:
            return "外国文学经典", "strong", f"foreign_title:{w}"

    # 7) 工具书：书名/主题词
    th = [w for w in cb.TOOL if w in stem or w in h["title"]]
    if len(th) >= 1:
        return "工具书与杂项", "strong", f"tool_title:{th[0]}"

    # 8) 有中文作者名（2-4 汉字、无 ·）-> 中国现代文学
    if cr and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", cr):
        return "中国现代文学", "strong", f"cn_creator:{cr}"

    # 9) 无元数据（pdf 多数如此）：回到内容判据，但要收紧
    cat, conf, ev = cb.classify_book(text, stem)
    if cat == "外国文学经典" and conf == "strong" and "译名" in ev:
        names = int(re.search(r"译名(\d+)", ev).group(1)) if re.search(r"译名(\d+)", ev) else 0
        if names < 25:                 # 纯靠译名密度时要求更高，避免误伤中文原创
            return "未分类", "none", f"weak_foreign:{names}"
    return cat, conf, ev + "|content"


def _meta_pick(args):
    rel, ext = args
    m = get_meta(rel, ext)
    return rel, ext, m


def main(argv):
    global PLAN, META, CONV, SRC
    import argparse
    ap = argparse.ArgumentParser(
        description="用电子书元数据把出版书归入 7 大类",
        epilog="meta 阶段抽元数据，apply 阶段回写计划 CSV 的 cat/conf/bucket")
    ap.add_argument("stage", choices=["meta", "apply"])
    ap.add_argument("--plan", required=True)
    ap.add_argument("--meta", required=True, help="元数据 CSV（可续跑）")
    ap.add_argument("--conv", default="", help="转换报告 CSV（取 out 列读正文）")
    ap.add_argument("--src", required=True, help="源根目录")
    a = ap.parse_args(argv)
    PLAN, META, CONV, SRC = a.plan, a.meta, a.conv, a.src
    stage = a.stage
    plan = [r for r in csv.DictReader(io.open(PLAN, encoding="utf-8-sig"))]
    conv = {}
    if CONV and os.path.exists(CONV):
        conv = {r["src_rel"]: r for r in csv.DictReader(io.open(CONV, encoding="utf-8-sig"))
                if r.get("src_rel")}

    if stage == "meta":
        done = set()
        if os.path.exists(META):
            done = {r["src_rel"] for r in csv.DictReader(io.open(META, encoding="utf-8-sig"))}
        rows = [r for r in plan if r["keeper"] == "1" and r["ext"] != ".txt"
                and r["src_rel"] not in done]
        print(f"待抽元数据 {len(rows)} 本（已有 {len(done)}）", flush=True)
        new = not os.path.exists(META)
        fh = io.open(META, "a", encoding="utf-8-sig" if new else "utf-8", newline="")
        w = csv.writer(fh)
        if new:
            w.writerow(["src_rel", "ext", "title", "creator", "publisher", "lang"])
        import multiprocessing as mp
        args = [(r["src_rel"], r["ext"]) for r in rows]
        with mp.Pool(5) as pool:
            for i, (rel, ext, m) in enumerate(pool.imap_unordered(_meta_pick, args,
                                                                  chunksize=8), 1):
                w.writerow([rel, ext, m.get("title", ""), m.get("creator", ""),
                            m.get("publisher", ""), m.get("lang", "")])
                if i % 200 == 0:
                    fh.flush()
                    print(f"  {i}/{len(rows)}", flush=True)
        fh.flush()
        fh.close()
        print("元数据抽取完成 ->", META)
        return 0

    # apply
    meta = {r["src_rel"]: r for r in csv.DictReader(io.open(META, encoding="utf-8-sig"))}
    changed = 0
    for r in plan:
        if r["keeper"] != "1" or r["ext"] == ".txt":
            continue
        c = conv.get(r["src_rel"])
        text = ""
        if c and c["ok"] == "1" and os.path.exists(c["out"]):
            with io.open(c["out"], encoding="utf-8", errors="replace") as fh:
                text = fh.read(160000)
        stem = os.path.splitext(r["filename"])[0]
        cat, conf, ev = judge(meta.get(r["src_rel"], {}), stem, text)
        r["cat"], r["conf"] = cat, conf
        if cat == "未分类" or conf == "none":
            r["bucket"] = "_manual"
        elif cat in WEB_CATS:
            r["bucket"] = (f"{NET}/_inbox/{cat}" if conf == "weak" else f"{NET}/{cat}")
        else:
            b = pub_bucket(cat, text, meta.get(r["src_rel"], {}), stem)
            r["bucket"] = b if conf != "weak" else b + "/_待确认"
        r["_ev"] = ev
        changed += 1
    cols = [c for c in plan[0].keys() if c != "_ev"]
    with io.open(PLAN, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(plan)
    import collections
    print(f"回写 {changed} 行")
    print("类别分布：")
    for k, v in collections.Counter(
            r["cat"] for r in plan if r["keeper"] == "1" and r["ext"] != ".txt").most_common():
        print(f"  {k:<14}{v:>5}")
    print("置信度：", dict(collections.Counter(
        r["conf"] for r in plan if r["keeper"] == "1" and r["ext"] != ".txt").most_common()))
    return 0


if __name__ == "__main__":
    if "-h" in sys.argv or "--help" in sys.argv:
        print(__doc__)
        raise SystemExit(0)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
