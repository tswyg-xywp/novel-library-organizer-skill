# -*- coding: utf-8 -*-
"""再分 06_网络文学/未分类 的 1233 本。
出版名著(有 #类别:世界名著 头 / 来自 书籍\\ 或 wyg下载的小说-md) -> 01/04/05/07 按国别作者
网文 -> 用 source_path 原始目录 + 文件名标签 + 正文词频(argmax，不设阈值) -> 06 各题材
武侠名家 -> 02；乱码损坏/无信号 -> 保留 未分类
先 DRY_RUN 审查，改 False 执行移动。
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import sqlite3, os, re, shutil, csv, sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, r'E:\_小说整理工作区')
import organize_lite as o

DB = r'E:\_小说整理工作区\state.sqlite'
BASE = r'E:\wyg小说库\版权著作&小说'
MAN = r'E:\_小说整理工作区\00_manifest\manifest_rebuild.csv'
DRY_RUN = False

# ---------- 06 题材子目录映射 ----------
CAT06 = {
 '玄幻':'玄幻奇幻','仙侠':'仙侠武侠','武侠':'仙侠武侠',
 '都市':'都市青春','青春':'都市青春','历史':'历史军事','军事':'历史军事',
 '科幻':'科幻灵异悬疑','灵异':'科幻灵异悬疑','悬疑':'科幻灵异悬疑',
 '同人':'耽美同人','耽美':'耽美同人','言情':'言情宫斗','竞技':'竞技',
}

# ---------- 国别标注（版权页/CIP/作者前缀） ----------
COUNTRY_PAT = re.compile(
 r'[\[\(【（]\s*(日本|日|美国|美|英国|英|法国|法|德国|德|俄国|俄|苏联|苏|意大利|意|'
 r'西班牙|西|奥地利|奥|丹麦|挪威|瑞典|瑞士|波兰|荷兰|比利时|爱尔兰|葡萄牙|希腊|'
 r'捷克|匈牙利|罗马尼亚|保加利亚|阿尔巴尼亚|南斯拉夫|加拿大|澳大利亚|巴西|阿根廷|'
 r'墨西哥|智利|哥伦比亚|古巴|秘鲁|印度|以色列|土耳其|埃及|南非|尼日利亚|韩国|韩|'
 r'新西兰|冰岛|芬兰|乌克兰|格鲁吉亚|黎巴嫩|伊朗|伊拉克|叙利亚|摩洛哥|菲律宾|'
 r'泰国|越南|印尼|马来西亚|新加坡|巴基斯坦|孟加拉|斯里兰卡|尼泊尔)\s*[\]\)】）]')
# CIP 形如「中篇小说—日本—现代」「长篇小说－美国－现代」
CIP_PAT = re.compile(r'(?:小说|文学|作品|集)[—－\-–]\s*([\u4e00-\u9fff]{2,8})\s*[—－\-–]')

JP_AUTH = set('''最果夕日 村上春树 东野圭吾 川端康成 太宰治 芥川龙之介 夏目漱石 三岛由纪夫 大江健三郎
渡边淳一 宫部美雪 京极夏彦 绫辻行人 安倍夜郎 松本清张 森鸥外 谷崎润一郎 岛崎藤村 星新一
伊坂幸太郎 乙一 凑佳苗 角田光代 青山七惠 吉本芭娜娜 小川洋子 是枝裕和 黑柳彻子 井上靖
司马辽太郎 山崎丰子 藤泽周平 横沟正史 江户川乱步 岛田庄司 森村诚一 西村京太郎 赤川次郎
安部公房 志贺直哉 武者小路实笃 堀辰雄 井伏鳟二 泉镜花 永井荷风 樋口一叶 坂口安吾
村上龙 山田咏美 柳美里 多和田叶子 川上弘美 小川未明 新美南吉 宫泽贤治 田中芳树'''.split())
RU_AUTH = set('''托尔斯泰 陀思妥耶夫斯基 果戈里 屠格涅夫 契诃夫 高尔基 肖洛霍夫 帕斯捷尔纳克
索尔仁尼琴 布尔加科夫 纳博科夫 莱蒙托夫 普希金 冈察洛夫 奥斯特洛夫斯基 车尔尼雪夫斯基
阿赫玛托娃 茨维塔耶娃 马雅可夫斯基 叶赛宁 巴别尔 左琴科 普拉东诺夫 格罗斯曼 艾特玛托夫
拉斯普京 舒克申 阿斯塔菲耶夫 别林斯基 赫尔岑 涅克拉索夫'''.split())
CN_AUTH = set('''鲁迅 周树人 余华 莫言 老舍 王小波 沈从文 巴金 茅盾 钱钟书 钱锺书 张爱玲 路遥 贾平凹
王安忆 苏童 王蒙 铁凝 陈忠实 史铁生 林语堂 郁达夫 郭沫若 丁玲 冰心 朱自清 萧红 汪曾祺 刘震云
阿城 二月河 高阳 李碧华 三毛 亦舒 龙应台 白先勇 叶圣陶 周作人 废名 孙犁 宗璞 迟子建 麦家
格非 阎连科 韩少功 张炜 张承志 霍达 古华 李锐 残雪 王朔 冯骥才 张洁 张贤亮 高行健 蒋子龙
梁晓声 周克芹 莫应丰 姚雪垠 凌力 唐浩明 熊召政 都梁 兰晓龙 刘慈欣 郝景芳 王晋康 韩松 江南
毕飞宇 池莉 方方 刘醒龙 叶兆言 范小青 林白 陈染 徐坤 邱华栋 东西 鬼子 李洱 刘庆邦 石钟山
蔡骏 那多 天下霸唱 南派三叔 当年明月 曹文轩 郑渊洁 秦文君 沈石溪 杨红樱 金庸 古龙 梁羽生
温瑞安 琼瑶 席绢 于晴 古灵 典心 单飞雪 严歌苓 张翎 虹影 虹影 毕淑敏 池莉 方方 刘醒龙
叶兆言 范小青 林白 陈染 徐坤 邱华栋 李洱 刘庆邦 石钟山 周大新 徐贵祥 柳建伟
韩寒 九把刀 郭敬明 安妮宝贝 庆山 张悦然 笛安 八月长安 辛夷坞 桐华 匪我思存 顾漫'''.split())
OTHER_REGION = {'阿尔巴尼亚','印度','以色列','土耳其','埃及','南非','尼日利亚','韩国','韩',
 '巴西','阿根廷','墨西哥','智利','哥伦比亚','古巴','秘鲁','伊朗','伊拉克','黎巴嫩','摩洛哥',
 '菲律宾','泰国','越南','印尼','马来西亚','新加坡','巴基斯坦','孟加拉','斯里兰卡','尼泊尔',
 '澳大利亚','新西兰','加拿大','南斯拉夫','罗马尼亚','保加利亚','匈牙利','捷克','希腊','葡萄牙'}

# 源路径中的「出版书/名著/社科」目录（命中即按出版书处理，不按网文题材）
PUB_PATH = re.compile(
 r'\\(?:世界名著|文学名著|文学经典|古典名著|当代小说|人文社科|世界名人名著|'
 r'综合类图书|综合图书|中国小说|外国小说|中国文学|近现代作品|国学|中国古典文学|'
 r'散文诗集随笔|豆瓣图书TOP250|1500本当当|1511本当当|当当网电子书|书籍-书籍)', re.I)
# 标题里出现这些作家名 -> 出版书（用于混在打包合集里的名著）
TITLE_AUTH = set('''余华 萧红 郁达夫 阎连科 卡夫卡 司汤达 莫泊桑 海明威 茨威格 村上春树 东野圭吾
鲁迅 老舍 沈从文 巴金 茅盾 张爱玲 王小波 汪曾祺 贾平凹 莫言 苏童 王安忆 路遥 陈忠实
麦家 格非 迟子建 王朔 冯骥才 严歌苓 钱钟书 钱锺书 林语堂 朱自清 冰心 丁玲 郭沫若
托尔斯泰 陀思妥耶夫斯基 契诃夫 高尔基 屠格涅夫 果戈里 雨果 巴尔扎克 狄更斯 马克·吐温
欧·亨利 杰克·伦敦 毛姆 加缪 马尔克斯 福楼拜 左拉 大仲马 小仲马 塞万提斯 但丁 歌德
川端康成 太宰治 芥川龙之介 安倍夜郎 松本清张 京极夏彦 宫部美雪 伊坂幸太郎 罗素 荣格
弗洛伊德 尼采 叔本华 柏拉图 康德 黑格尔 卡尔维诺 博尔赫斯 昆德拉 纳博科夫
韩寒 九把刀 黄易 亦舒 李碧华 张小娴 席慕蓉 龙应台'''.split())
# 明确的名著书名（路径未标名著但确实是名著）
CLASSIC_BOOK = re.compile(r'华氏451|洛丽塔|红与黑|漂亮朋友|百年孤独|'
 r'悲惨世界|巴黎圣母院|安娜·卡列尼娜|战争与和平|罪与罚|复活|堂吉诃德|老人与海|'
 r'了不起的盖茨比|简·爱|呼啸山庄|傲慢与偏见|小王子|局外人|变形记|城堡|尤利西斯', re.I)
# 07 工具书/社科（书名明显非小说；收窄，避免「XX文集」误伤小说）
SOCIAL_PAT = re.compile(
 r'哲学|心理学|社会学|人类学|政治学|经济学|逻辑学|伦理学|宗教学|精神分析|'
 r'写作课|写作技巧|学术|思想史|文化史|通史|国学|'
 r'菜根谭|论语|道德经|庄子|易经|孙子兵法|资治通鉴|史记|说文解字|增广贤文|围炉夜话', re.I)

# 武侠名家（新派，进 02_武侠与仙侠/现代武侠）
WUXIA_AUTH = set('''金庸 古龙 梁羽生 温瑞安 诸葛青云 独孤红 司马翎 卧龙生 慕容美 陈青云 柳残阳
东方玉 萧逸 上官鼎 还珠楼主 王度庐 郑证因 宫白羽 朱贞木 平江不肖生 云中岳 高庸 秦红
雪雁 孙玉鑫 司马紫烟 曹若冰 秋梦痕 伴霞楼主 武陵樵子 欧阳云飞 夕照红 蛊上九 黄易'''.split())
MASTER_DIR = {'金庸':'金庸全集','古龙':'古龙全集','梁羽生':'梁羽生温瑞安等','温瑞安':'梁羽生温瑞安等'}

# 路径/文件名关键词 -> 题材（越靠后的路径组件权重越高）
PATH_KW = [
 ('玄幻奇幻','玄幻奇幻 东方玄幻 西方奇幻 异世 异界 魔法 修真 斗气 魂环 斗罗 兽人 女强 魔兽 妖兽 洪荒'.split()),
 ('仙侠武侠','仙侠 修仙 武侠 江湖 剑仙 宗门 古典仙侠 传统武侠 国术'.split()),
 ('历史军事','架空历史 架空 种田 古言 宫斗 宅斗 王朝 历史军事 民国 年代文 七零 六零 八零 九零 抗战 谍战 特种兵 军旅 清穿 明穿 唐穿 汉末 三国 隋唐 大秦 大明'.split()),
 ('科幻灵异悬疑','恐怖 惊悚 悬疑 推理 侦探 盗墓 灵异 鬼故事 蔡骏 末世 丧尸 星际 机甲 科幻 无限流 刑侦 犯罪 法医'.split()),
 ('言情宫斗','甜文 宠文 言情 现言 古代言情 现代言情 总裁 豪门 婚恋 先婚后爱 追妻 契约婚姻 嫡女 庶女 王妃 皇后 丫鬟 甜宠'.split()),
 ('都市青春','都市 职场 商战 娱乐圈 校园 青春 学霸 同桌 暗恋 高考 都市生活 神医 兵王 赘婿 花火 按作者分类'.split()),
 ('耽美同人','耽美 纯爱 同人 综漫 二次元 衍生 bl 双男主'.split()),
 ('竞技','电竞 网游 竞技 体育 足球 篮球 棋魂 赛车'.split()),
]

def read_head(p, n=24000):
    try:
        with open(p,'rb') as f: b=f.read(n)
        return b.decode('utf-8','replace')
    except Exception:
        return ''

def country_of(head, author, title, path=''):
    a = (author or '').strip()
    a_clean = re.sub(r'[\[\(【（].*?[\]\)】）]','',a).strip()
    a_clean = a_clean.replace('・','·').replace('•','·').replace('．','·')
    # 1) 作家名表优先（作者字段/标题/来源路径，避免正文里「[美]译者」之类干扰）
    blob = a_clean + ' ' + (title or '') + ' ' + (path or '')
    for nm in JP_AUTH:
        if nm and nm in blob: return '日本'
    for nm in RU_AUTH:
        if nm and nm in blob: return '俄国'
    for nm in CN_AUTH:
        if nm and nm in blob: return '中国'
    # 2) 版权页/CIP 国别标注
    m = COUNTRY_PAT.search(head[:8000])
    if m:
        c = m.group(1)
        if c in ('日','日本'): return '日本'
        if c in ('俄','俄国','苏','苏联'): return '俄国'
        if c in OTHER_REGION: return '其他地区'
        return '欧美'
    m = CIP_PAT.search(head[:8000])
    if m:
        c = m.group(1)
        if '日本' in c: return '日本'
        if any(x in c for x in ('俄','苏')): return '俄国'
        if any(x in c for x in OTHER_REGION): return '其他地区'
        if re.search(r'[\u4e00-\u9fff]', c) and len(c)>=2: return '欧美'
    # 3) 标题里的国别标注
    m = COUNTRY_PAT.search(title or '')
    if m:
        c=m.group(1)
        if c in ('日','日本'): return '日本'
        if c in ('俄','俄国','苏','苏联'): return '俄国'
        if c in OTHER_REGION: return '其他地区'
        return '欧美'
    # 4) 作者名形态：含间隔号=音译外国名；纯中文短名=中国
    if '·' in a_clean or '・' in a or '•' in a: return '欧美'
    if a_clean and re.fullmatch(r'[\u4e00-\u9fff]{2,4}', a_clean): return '中国'
    return '欧美'

def is_published(r, head):
    if re.search(r'^#\s*类别[:：]\s*(世界名著|禁书情色)', head, re.M): return True
    rel = (r['rel_path'] or '').replace('/','\\')
    if rel.startswith('书籍\\') or rel.startswith('wyg下载的小说-md'): return True
    sp = (r['source_path'] or '').replace('/','\\')
    if sp.startswith('书籍\\'): return True
    if PUB_PATH.search(sp) or PUB_PATH.search('\\'+rel): return True
    title = r['title'] or ''
    if CLASSIC_BOOK.search(title): return True
    if any(nm and nm in title for nm in TITLE_AUTH): return True
    # 「XX短篇精选集/小说选/作品集」且带作者名特征 -> 出版书
    if re.search(r'短篇(?:精选|小说|集|选)|小说选|精选集|作品集|文集|全集', title) and \
       (r['author'] or any(nm in title for nm in TITLE_AUTH)):
        return True
    # 来源路径是「某作家作品集/合集」-> 出版书（如 韩寒作品集、九把刀合集）
    if re.search(r'作品集|文集|全集|合集', sp) and any(nm in sp for nm in TITLE_AUTH):
        return True
    return False

def web_genre(r, head):
    """返回 06 子目录名 或 None"""
    title = r['title'] or ''
    sp = (r['source_path'] or r['rel_path'] or '').replace('/','\\')
    parts = sp.split('\\')[:-1]          # 去掉文件名
    score = Counter()
    # 1) 武侠名家（作者字段 / 文件名 -作者_ 形式）
    author = r['author'] or ''
    blob = title + ' ' + author
    for a in WUXIA_AUTH:
        if a in blob:
            return ('02', MASTER_DIR.get(a,'现代武侠'))
    # 2) 路径组件关键词：越靠后权重越高；同一题材只取最强命中
    #    （避免「穿越重生合集\3100穿越重生\穿越重生」重复累加压过特异词）
    path_score = {}
    for depth, comp in enumerate(parts):
        w = 2 + depth * 2
        for sub, kws in PATH_KW:
            for kw in kws:
                if kw in comp:
                    path_score[sub] = max(path_score.get(sub, 0), w)
    for sub, w in path_score.items():
        score[sub] += w
    # 3) 文件名标签
    for sub, kws in PATH_KW:
        for kw in kws:
            if kw in title:
                score[sub] += 6
    if '穿越重生' in title:      # 文件名显式标签，仍归历史军事
        score['历史军事'] += 8
    # 4) 正文词频（argmax，无阈值）
    body = o.YAML_RE.sub('', head, count=1)
    ccnt = Counter(); wcnt = Counter()
    for mm in o.strong_re().finditer(body): ccnt[o.STRONG_INDEX[mm.group(0)]] += 1
    for mm in o.weak_re().finditer(body): wcnt[o.WEAK_INDEX[mm.group(0)]] += 1
    for g,k in ccnt.items():
        score[CAT06.get(g)] += min(k,8)*2
    for g,k in wcnt.items():
        score[CAT06.get(g)] += min(k,10)*1
    score.pop(None, None)
    # 5) 显式标签行
    for t in o._extract_tags(body[:16000]):
        for g in o.TAG_MAP.get(t, []):
            if g in CAT06: score[CAT06[g]] += 3
    if not score: return None
    best = score.most_common()
    return ('06', best[0][0])

def is_garbled(head):
    body = o.YAML_RE.sub('', head, count=1)
    if len(body) < 200: return False
    sample = body[:1500]
    ctrl = len(re.findall(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]', sample))
    cjk = len(re.findall(r'[\u4e00-\u9fff]', sample))
    return ctrl > 30 or (cjk < len(sample)*0.05 and ctrl > 5)

def wuxia_dir(r):
    """仅凭文件名/作者识别武侠名家（不依赖正文，乱码文件也能判）"""
    blob = (r['title'] or '') + ' ' + (r['author'] or '')
    for a in WUXIA_AUTH:
        if a in blob:
            return MASTER_DIR.get(a, '现代武侠')
    return None

def decide(r, head):
    w = wuxia_dir(r)
    if w:
        return (f'02_武侠与仙侠/{w}', '武侠名家')
    if is_garbled(head):
        return ('06_网络文学/未分类', '乱码损坏')
    if is_published(r, head):
        title = r['title'] or ''
        if SOCIAL_PAT.search(title):
            return ('07_工具书与杂项/哲学心理学社科', '社科/国学')
        sp_all = ((r['source_path'] or '') + ' ' + (r['rel_path'] or '')).replace('/','\\')
        # 来源目录明确是「中国」类 -> 直接归 01/05，避免默认落到欧美
        if re.search(r'\\(?:当代小说|中国小说|中国文学|近现代作品|中国古典文学|国学|古典名著)', sp_all):
            if re.search(r'\\(?:古典名著|国学|中国古典文学)', sp_all):
                return ('01_中国古典文学/史书国学', '中国古典')
            return ('05_中国现代文学/现当代名家', '中国现当代')
        c = country_of(head, r['author'], title, sp_all)
        if c == '中国':
            if re.search(r'菜根谭|论语|道德经|庄子|易经|孙子兵法|史记|资治通鉴|增广贤文|围炉夜话|诗经|楚辞|山海经', title):
                return ('01_中国古典文学/史书国学', '中国古典')
            return ('05_中国现代文学/现当代名家', '中国现当代')
        if c == '日本': return ('04_外国文学经典/日本文学', '日本')
        if c == '俄国': return ('04_外国文学经典/俄国苏俄文学', '俄国苏俄')
        if c == '欧美': return ('04_外国文学经典/欧美文学', '欧美')
        return ('04_外国文学经典/其他地区文学', '其他地区')
    g = web_genre(r, head)
    if g is None:
        return ('06_网络文学/未分类', '无信号')
    top, sub = g
    if top == '02': return (f'02_武侠与仙侠/{sub}', '武侠名家')
    return (f'06_网络文学/{sub}', '网文题材')

# ---------------- 主流程 ----------------
con = sqlite3.connect(DB); con.row_factory = sqlite3.Row; cur = con.cursor()
cur.execute("SELECT id,dst_path,title,author,rel_path,source_path,category FROM files "
            "WHERE kept=1 AND is_novel=1 AND dst_path LIKE '%未分类%'")
rows = [dict(x) for x in cur.fetchall()]
print('待细分:', len(rows), flush=True)
with ThreadPoolExecutor(max_workers=16) as ex:
    heads = list(ex.map(lambda r: read_head(r['dst_path']), rows))
res = [decide(r, h) for r, h in zip(rows, heads)]
dist = Counter(x[0] for x in res); why = Counter(x[1] for x in res)
print('\n=== 目标分布 ===')
for k,v in dist.most_common(): print(f'  {k}: {v}')
print('\n=== 判定依据 ===')
for k,v in why.most_common(): print(f'  {k}: {v}')
print('\n=== 抽样（每个目标前6条）===')
seen = Counter()
for r, (tgt, whyv) in zip(rows, res):
    if seen[tgt] < 6:
        seen[tgt] += 1
        print(f'  [{tgt}] ({whyv}) {r["title"][:52]}')
if DRY_RUN:
    print('\n[DRY_RUN] 未移动。确认后改 DRY_RUN=False')
    sys.exit(0)

# ---------------- 执行 ----------------
moved = 0; failed = []
for r, (tgt, whyv) in zip(rows, res):
    old = r['dst_path']
    if tgt == '06_网络文学/未分类':
        continue                       # 保留原位
    tdir = os.path.join(BASE, *tgt.split('/'))
    os.makedirs(tdir, exist_ok=True)
    fname = os.path.basename(old.replace('/','\\'))
    new = os.path.join(tdir, fname)
    if os.path.exists(new):
        b,e = os.path.splitext(fname); i=2
        while os.path.exists(new):
            new = os.path.join(tdir, f'{b} ({i}){e}'); i+=1
    src = old if os.path.exists(old) else old.replace('/','\\')
    try:
        shutil.move(src, new)
        cur.execute('UPDATE files SET dst_path=? WHERE id=?', (new, r['id']))
        moved += 1
    except Exception as e:
        failed.append((old, new, str(e)))
con.commit()
print(f'\n已移动: {moved}, 失败: {len(failed)}')
for f in failed[:20]: print('  FAIL', f)

# 校验
cur.execute('SELECT id,dst_path FROM files WHERE kept=1 AND is_novel=1')
miss = sum(1 for _,d in cur.fetchall() if not os.path.exists(d))
def cnt(p):
    n=0
    for dp,_,fs in os.walk(p): n += len([x for x in fs if x.lower().endswith('.md')])
    return n
print('DB dst_path 缺失:', miss, ' 磁盘总数:', cnt(BASE))

# 重建 manifest
with open(MAN,'w',newline='',encoding='utf-8-sig') as f:
    w=csv.writer(f); w.writerow(['id','title','author','old_category','new_folder','new_dst','sha256'])
    cur.execute('SELECT id,title,author,category,dst_path,sha256 FROM files WHERE kept=1 AND is_novel=1')
    for rid,title,author,cat,dst,sha in cur.fetchall():
        w.writerow([rid,title,author,cat,os.path.relpath(dst,BASE).replace('\\','/'),dst,sha])
print('manifest ->', MAN)
