#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出版书分类器：把转换后的 txt 归入现有 7 大类。

只读 + 出决策表；--apply 才真的复制文件。
分类依据按证据强弱排序，每条都写进 evidence 便于复核：
  1. 书名/作者命中古典小说、武侠名家
  2. 书名命中传记纪实形态
  3. 作者国籍 → 04 外国文学子类
  4. 中国现当代名家 → 05
  5. 网文形态关键词 → 06
  6. 实用书关键词 → 07 各子类
  7. 都不中 → 07/未分类（低置信，待人工）

用法：
  python classify_pub.py                 # 只出决策表
  python classify_pub.py --apply         # 复制到成品库
"""
import argparse
import collections
import csv
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, '00_manifest')
REPORT = os.path.join(OUT, 'pub_all.csv')
DECISION = os.path.join(OUT, 'pub_classify.csv')
LIB = r'E:\wyg小说库\版权著作&小说'

# ---------------- 词表 ----------------
CLASSIC = re.compile(
    r'红楼梦|三国演义|水浒传|西游记|金瓶梅|儒林外史|聊斋|三言二拍|喻世明言|警世通言|'
    r'醒世恒言|初刻拍案惊奇|二刻拍案惊奇|镜花缘|封神演义|东周列国|隋唐演义|说岳全传|'
    r'官场现形记|老残游记|孽海花|二十年目睹之怪现状|世说新语|搜神记|阅微草堂笔记|'
    r'三侠五义|小五义|儿女英雄传|醒世姻缘传|牡丹亭|西厢记|桃花扇|长生殿|'
    r'诗经|楚辞|论语|道德经|庄子|孟子|荀子|韩非子|史记|汉书|后汉书|资治通鉴|'
    r'战国策|左传|国语|山海经|淮南子|抱朴子|文心雕龙|人间词话|古文观止|唐诗三百首|'
    r'宋词三百首|元曲|乐府诗集')

WUXIA_AUTH = re.compile(
    r'金庸|查良镛|古龙|熊耀华|梁羽生|陈文统|温瑞安|黄易|司马翎|诸葛青云|卧龙生|'
    r'独孤红|萧逸|柳残阳|陈青云|上官鼎|王度庐|还珠楼主|平江不肖生|朱贞木|倪匡')
WUXIA_KW = re.compile(r'武侠|江湖|剑客|侠客|刀客|门派|武林|镖局|侠影|剑侠|奇侠')

BIO_KW = re.compile(
    r'自传|他传|传记|回忆录|口述|访谈录|对谈|日记|札记|手记|纪实|见闻录|'
    r'亲历|往事|年谱|评传|传略|的一生|传$|小传|外传|正传')
BIO_AUTHOR_HINT = re.compile(r'自传|回忆录|口述')

JP = '日本文学'
RU = '俄国苏俄文学'
EUUS = '欧美文学'
OTHER = '其他地区文学'
COUNTRY_MAP = {
    '日': JP, '俄': RU, '苏': RU, '苏联': RU,
    '美': EUUS, '英': EUUS, '法': EUUS, '德': EUUS, '意': EUUS, '西班牙': EUUS,
    '葡萄牙': EUUS, '荷': EUUS, '爱尔兰': EUUS, '奥地利': EUUS, '瑞士': EUUS,
    '瑞典': EUUS, '挪威': EUUS, '丹麦': EUUS, '芬兰': EUUS, '冰岛': EUUS,
    '波兰': EUUS, '捷克': EUUS, '匈牙利': EUUS, '希腊': EUUS, '加拿大': EUUS,
    '澳大利亚': EUUS, '新西兰': EUUS, '比利时': EUUS, '罗马尼亚': EUUS,
    '塞尔维亚': EUUS, '乌克兰': EUUS,
    '韩': OTHER, '印度': OTHER, '巴西': OTHER, '阿根廷': OTHER, '哥伦比亚': OTHER,
    '智利': OTHER, '秘鲁': OTHER, '墨西哥': OTHER, '以色列': OTHER, '土耳其': OTHER,
    '埃及': OTHER, '南非': OTHER, '尼日利亚': OTHER, '伊朗': OTHER, '越南': OTHER,
    '泰国': OTHER, '马来西亚': OTHER, '新加坡': OTHER,
}
NAT_RE = re.compile(r'[\[（(【]\s*([^\]）)】]{1,6}?)\s*[\]）)】]')

JP_AUTH = re.compile(
    r'村上春树|东野圭吾|川端康成|太宰治|三岛由纪夫|芥川龙之介|宫泽贤治|夏目漱石|'
    r'谷崎润一郎|安部公房|大江健三郎|吉本芭娜娜|是枝裕和|小川糸|伊坂幸太郎|'
    r'京极夏彦|宫部美雪|凑佳苗|乙一|朱川凑人|最果夕日|宫尾登美子|辻村深月|'
    r'北山猛邦|涩泽龙彦|小林泰三|彩濑圆|渡边淳一|松本清张|江户川乱步|'
    r'高罗佩|山冈庄八|司马辽太郎|盐野七生|内藤湖南|宫本百合子|小泉八云')
RU_AUTH = re.compile(
    r'托尔斯泰|陀思妥耶夫斯基|契诃夫|屠格涅夫|果戈理|普希金|莱蒙托夫|高尔基|'
    r'肖洛霍夫|帕斯捷尔纳克|索尔仁尼琴|纳博科夫|布罗茨基|扎米亚京|布尔加科夫|'
    r'阿赫玛托娃|茨维塔耶娃|曼德尔施塔姆|巴别尔|普拉东诺夫|格罗斯曼')
FOREIGN_AUTH = re.compile(
    r'麦克尤恩|巴恩斯|麦克劳德|马尔克斯|博尔赫斯|卡夫卡|昆德拉|卡尔维诺|艾柯|'
    r'普鲁斯特|福克纳|海明威|菲茨杰拉德|塞林格|冯内古特|石黑一雄|奈保尔|鲁西迪|'
    r'阿特伍德|门罗|奥兹|菲利普·罗斯|德里罗|品钦|巴思|波拉尼奥|略萨|科塔萨尔|'
    r'富恩特斯|帕慕克|奥威尔|赫胥黎|伍尔夫|乔伊斯|劳伦斯|狄更斯|哈代|奥斯汀|'
    r'勃朗特|司汤达|巴尔扎克|福楼拜|左拉|莫泊桑|雨果|大仲马|小仲马|加缪|萨特|'
    r'纪德|尤瑟纳尔|杜拉斯|图尼埃|勒克莱齐奥|莫迪亚诺|托马斯·曼|黑塞|里尔克|'
    r'卡内蒂|耶利内克|伯恩哈德|聚斯金德|格拉斯|茨威格|卡夫卡|里尔克|'
    r'斯蒂芬·弗莱|斯蒂芬·金|阿加莎|克里斯蒂|柯南·道尔|凡尔纳|威尔斯|'
    r'奥斯特|麦卡锡|福莱特|克莱儿|蕾秋|蕾切尔|埃勒里|奎因|拉尔斯|克卜勒|'
    r'伊斯梅尔|卡达莱|奥尔罕|阿兰|德波顿|米兰·昆德拉|伊恩|朱利安|'
    r'豪尔赫|路易斯|加西亚|胡安|鲁尔福|阿斯图里亚斯|聂鲁达|佩索阿|萨拉马戈')

CN_MODERN_AUTH = re.compile(
    r'王朔|王安忆|刘震云|莫言|余华|苏童|格非|毕飞宇|迟子建|阿来|贾平凹|阎连科|'
    r'严歌苓|张爱玲|白先勇|王小波|阿城|韩少功|史铁生|路遥|陈忠实|金宇澄|麦家|'
    r'刘慈欣|郝景芳|韩寒|郭敬明|张悦然|笛安|七堇年|马伯庸|紫金陈|那多|蔡骏|'
    r'叶兆言|池莉|方方|铁凝|张抗抗|徐则臣|李洱|东西|艾伟|田耳|双雪涛|班宇|郑执|'
    r'沈从文|老舍|巴金|茅盾|鲁迅|萧红|张恨水|林语堂|钱锺书|钱钟书|汪曾祺|'
    r'三毛|亦舒|席慕蓉|余光中|张晓风|龙应台|简媜|蒋勋|舒国治|朱天文|朱天心|'
    r'葛亮|滕肖澜|许葆云|阿乙|闻若婷|胡敏|陈百忧')

CN_CLASSIC_AUTH = re.compile(r'曹雪芹|施耐庵|罗贯中|吴承恩|蒲松龄|吴敬梓|冯梦龙|凌濛初')

WEB_KW = re.compile(
    r'玄幻|仙侠|修真|修仙|穿越|重生|系统|总裁|宫斗|快穿|无限流|女配|逆袭|'
    r'赘婿|龙婿|战神|神医|兵王|玄界|苍穹|星辰变|斗罗|斗破|全职高手|万相|大道|'
    r'凡人|诛仙|遮天|盘龙|神墓|星辰|圣墟|诡秘|剑来|大道朝天|庆余年|雪中悍刀行')

UTIL = [
    ('哲学心理学社科', re.compile(
        r'心理学|哲学|社会学|人类学|伦理学|美学|逻辑学|精神|思维|认知|心智|'
        r'情绪|焦虑|抑郁|自卑|自愈|疗愈|情商|性格|人格|MBTI|群体|乌合之众|'
        r'论语|孟子|庄子|佛|禅|冥想|正念|心理学入门|社会心理学')),
    ('经管与商业', re.compile(
        r'经济|金融|投资|理财|股票|基金|货币|银行|资本|商业|管理|营销|品牌|'
        r'战略|创业|公司|企业|职场|领导力|组织|供应链|财务|会计|审计|'
        r'增长|运营|定位|流量|销售|谈判|并购|IPO|上市|稻盛|德鲁克|波特')),
    ('科普自然', re.compile(
        r'科普|物理|化学|生物|数学|天文|宇宙|量子|基因|进化|细胞|细菌|病毒|'
        r'医学|健康|人体|大脑|神经|生态|自然|动物|植物|气候|碳|能源|科技|'
        r'人工智能|AI|算法|互联网|数据')),
    ('历史文化', re.compile(
        r'历史|史学|史料|王朝|帝国|战争|革命|文明|考古|文物|古代|近代|现代史|'
        r'制度|政治|外交|军事|边疆|民族|宗教|文化史|通史|断代|宋|唐|明|清|汉|秦')),
    ('生活育儿', re.compile(
        r'育儿|教养|亲子|孩子|儿童|父母|家庭|婚姻|生活|美食|菜谱|旅行|游记|'
        r'摄影|健身|养生|家居|收纳|穿搭|宠物|园艺')),
    ('教育学习', re.compile(
        r'教材|教辅|课程|学习法|考试|雅思|托福|英语|单词|语法|写作|阅读法|'
        r'笔记|记忆|时间管理|效率|方法论|工具书|词典|百科|指南|手册|入门')),
    ('文学评论', re.compile(
        r'文学史|诗话|词话|文论|批评|赏析|解读|导读|讲稿|讲义|谈|随笔|散文|'
        r'书评|读书|作品集|选集|全集|文集')),
]

CAT_DIR = {
    '01_中国古典文学': ['古典小说', '史书国学', '四大名著'],
    '02_武侠与仙侠': ['金庸全集', '古龙全集', '梁羽生温瑞安等', '现代武侠'],
    '03_人物传记与纪实': ['历史人物传记', '回忆录与纪实文学', '演艺文化名人', '现代商业政治人物'],
    '04_外国文学经典': ['俄国苏俄文学', '日本文学', '欧美文学', '其他地区文学'],
    '05_中国现代文学': ['现当代名家'],
    '06_网络文学': ['玄幻奇幻', '仙侠武侠', '都市青春', '言情宫斗', '历史军事',
                    '科幻灵异悬疑', '竞技', '耽美同人'],
    '07_工具书与杂项': ['写作指导', '哲学心理学社科', '经管与商业', '科普自然',
                        '历史文化', '生活育儿', '教育学习', '文学评论', '未分类'],
}



MOJI_RARE = '瀵瑗鐨锛鏄涓缁绗妫鍗鎴鍦鏂鑰夌鐩殑鏃鏋鑺墖娴疆'


def looks_mojibake(s):
    if not s:
        return False
    hit = sum(1 for c in s if c in MOJI_RARE)
    return hit >= 2 or (hit >= 1 and len(s) <= 12)


def fix_mojibake(s):
    """GBK 字节被当 UTF-8 读 / 反向，两种方向都试，失败原样返回。"""
    for enc, dec in (('gbk', 'utf-8'), ('utf-8', 'gbk'), ('latin1', 'utf-8')):
        try:
            t = s.encode(enc, errors='strict').decode(dec, errors='strict')
        except Exception:
            continue
        if t and '\ufffd' not in t and not looks_mojibake(t):
            return t
    return s


def resolve_name(row):
    """title/author 乱码时优先用源路径里的正常文件名回填。"""
    title = (row.get('title') or '').strip()
    author = (row.get('author') or '').strip()
    base = os.path.splitext(os.path.basename(row.get('src_path') or ''))[0]
    if looks_mojibake(title):
        cand = base if base and not looks_mojibake(base) else fix_mojibake(title)
        title = cand or title
    if looks_mojibake(author):
        author = fix_mojibake(author)
    # 源文件名常带「书名-作者」结构，乱码修复后也可能已含作者
    if not author and re.search(r'\s[-_—]\s', base):
        author = re.split(r'\s[-_—]\s', base, maxsplit=1)[1]
    return title, author


def nat_of(author):
    """从作者串里抽国籍，返回子类名或空。"""
    for m in NAT_RE.finditer(author or ''):
        raw = m.group(1)
        for k in sorted(COUNTRY_MAP, key=len, reverse=True):
            if k in raw:
                return COUNTRY_MAP[k]
    return ''


def classify(title, author, triage, score):
    """返回 (大类, 子类, 置信度, 依据)。"""
    t = title or ''
    a = author or ''
    both = t + ' ' + a

    # 1. 古典
    if CN_CLASSIC_AUTH.search(both) or CLASSIC.search(t):
        if re.search(r'红楼梦|三国演义|水浒传|西游记', t):
            return '01_中国古典文学', '四大名著', 'high', 'classic_four'
        if re.search(r'史记|汉书|资治通鉴|论语|道德经|庄子|诗经|楚辞|人间词话|古文观止', t):
            return '01_中国古典文学', '史书国学', 'high', 'classic_canon'
        return '01_中国古典文学', '古典小说', 'high', 'classic_novel'

    # 2. 武侠
    if WUXIA_AUTH.search(a):
        if re.search(r'金庸|查良镛', a):
            return '02_武侠与仙侠', '金庸全集', 'high', 'wuxia_jinyong'
        if re.search(r'古龙|熊耀华', a):
            return '02_武侠与仙侠', '古龙全集', 'high', 'wuxia_gulong'
        if re.search(r'梁羽生|温瑞安|陈文统', a):
            return '02_武侠与仙侠', '梁羽生温瑞安等', 'high', 'wuxia_liang'
        return '02_武侠与仙侠', '现代武侠', 'high', 'wuxia_other'
    if WUXIA_KW.search(t) and re.search(r'侠|剑|刀|江湖', t):
        return '02_武侠与仙侠', '现代武侠', 'mid', 'wuxia_kw'

    # 3. 传记纪实
    nat = nat_of(a)
    if not nat:
        if JP_AUTH.search(a):
            nat = JP
        elif RU_AUTH.search(a):
            nat = RU
        elif FOREIGN_AUTH.search(a):
            nat = EUUS
    if BIO_KW.search(t):
        conf = 'high' if BIO_AUTHOR_HINT.search(t) else 'mid'
        if re.search(r'演艺|明星|影人|导演|歌手|演员', t):
            return '03_人物传记与纪实', '演艺文化名人', conf, 'bio_celebrity'
        if re.search(r'商业|企业家|CEO|创业|公司|帝国|首富|创始人', t):
            return '03_人物传记与纪实', '现代商业政治人物', conf, 'bio_business'
        if re.search(r'纪实|回忆录|口述|访谈录|手记|日记|亲历|见闻', t):
            return '03_人物传记与纪实', '回忆录与纪实文学', conf, 'bio_memoir'
        return '03_人物传记与纪实', '历史人物传记', conf, 'bio_history'

    # 4. 外国文学
    if nat:
        # 有国籍但内容明显偏实用 → 进 07，不让国籍掩盖体裁
        if triage != 'novel':
            for sub, rx in UTIL:
                if rx.search(t):
                    return '07_工具书与杂项', sub, 'mid', 'util_over_nat:' + sub
        return '04_外国文学经典', nat, 'high' if triage == 'novel' else 'mid', 'foreign:' + nat

    # 5. 中国现当代名家
    if CN_MODERN_AUTH.search(a):
        return '05_中国现代文学', '现当代名家', 'high', 'cn_modern_author'

    # 6. 网文
    if WEB_KW.search(t):
        if re.search(r'仙侠|修真|修仙|飞升', t):
            return '06_网络文学', '仙侠武侠', 'mid', 'web_xianxia'
        if re.search(r'言情|总裁|宫斗|宠|嫁|婚|妃|娘|妾', t):
            return '06_网络文学', '言情宫斗', 'mid', 'web_romance'
        if re.search(r'玄幻|苍穹|星辰|大道|万相', t):
            return '06_网络文学', '玄幻奇幻', 'mid', 'web_fantasy'
        return '06_网络文学', '都市青春', 'low', 'web_generic'

    # 7. 实用书
    for sub, rx in UTIL:
        if rx.search(t):
            return '07_工具书与杂项', sub, 'mid', 'util:' + sub

    # 8. 兜底：triage 判为小说且分够高 → 中国现代文学；否则未分类
    if triage == 'novel' and float(score or 0) >= 3.0:
        return '05_中国现代文学', '现当代名家', 'low', 'novel_lowconf'
    return '07_工具书与杂项', '未分类', 'low', 'unmatched'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--dry-show', type=int, default=0)
    a = ap.parse_args()

    rows = [r for r in csv.DictReader(open(REPORT, encoding='utf-8-sig'))
            if r.get('dst')]
    print('已转换 %d 本' % len(rows))

    out = []
    for r in rows:
        title, author = resolve_name(r)
        cat, sub, conf, ev = classify(title, author,
                                      r.get('triage', ''), r.get('triage_score', ''))
        src = r['dst']
        stem = os.path.splitext(os.path.basename(src))[0]
        dst = os.path.join(LIB, cat, sub, stem + '.txt')
        out.append(dict(src_path=r['src_path'], txt=src, title=title,
                        author=author, triage=r.get('triage', ''),
                        score=r.get('triage_score', ''), category=cat, subcategory=sub,
                        confidence=conf, evidence=ev, dst_path=dst,
                        size=r.get('size', ''), chars=r.get('chars', '')))

    with open(DECISION, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)

    print('\n=== 大类分布 ===')
    for k, v in collections.Counter(r['category'] for r in out).most_common():
        print('  %-22s %5d' % (k, v))
    print('\n=== 置信度 ===')
    for k, v in collections.Counter(r['confidence'] for r in out).most_common():
        print('  %-6s %5d' % (k, v))
    print('\n=== 07 子类 ===')
    for k, v in collections.Counter(r['subcategory'] for r in out
                                    if r['category'].startswith('07')).most_common():
        print('  %-14s %5d' % (k, v))
    print('\n决策表:', DECISION)

    if a.dry_show:
        print('\n=== 抽样 %d 条 ===' % a.dry_show)
        import random
        random.seed(2)
        for r in random.sample(out, min(a.dry_show, len(out))):
            print('  [%s/%s/%s] %s | %s' % (r['category'][:2], r['subcategory'],
                                            r['confidence'], r['title'][:34],
                                            r['author'][:16]))

    if not a.apply:
        print('\n只读：未复制任何文件。加 --apply 才写成品库。')
        return 0

    # ---- 复制入库 ----
    ok = fail = 0
    errs = []
    for r in out:
        try:
            os.makedirs(os.path.dirname(r['dst_path']), exist_ok=True)
            base, ext = os.path.splitext(r['dst_path'])
            dst = r['dst_path']
            k = 2
            while os.path.exists(dst):
                dst = '%s__%d%s' % (base, k, ext)
                k += 1
            shutil.copy2(r['txt'], dst)
            r['dst_path'] = dst
            ok += 1
        except Exception as e:
            fail += 1
            errs.append('%s: %s' % (r['title'][:30], e))
    print('\n复制完成：成功 %d / 失败 %d' % (ok, fail))
    for e in errs[:5]:
        print('  [✗]', e)
    with open(DECISION, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
