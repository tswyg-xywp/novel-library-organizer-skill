# -*- coding: utf-8 -*-
"""出版书分类器：给 epub/pdf 转出的 txt 分到 7 大类里的出版类目。

网络小说那套词表（境界/宗门/总裁）对世界名著完全无效，必须另起一套判据。

判定顺序（命中即走，越靠前越可靠）
  1. 武侠与仙侠   —— 作者/书名命中金古梁温黄
  2. 人物传记与纪实 —— 书名含 传/回忆录/自述/口述/日记/年谱
  3. 中国古典文学 —— 章回体（第X回）+ 文言特征，或四大名著等书名
  4. 外国文学经典 —— 版权页/译者/出版社 + 西方译名，或书名在名著表里
  5. 中国现代文学 —— 现当代作家命中，或白话叙事且无外国文学特征
  6. 工具书与杂项 —— 心理学/经济/哲学/科普/历史/写作/教育/医学 等学科词
  兜底 -> 05 或 04 的低置信，进 _inbox

输出与网文分类器一致的 (cat, conf, ev)，便于走同一条入库流水线。
"""
import io
import os
import re

WUXIA_AUTHOR = ["金庸", "古龙", "梁羽生", "温瑞安", "黄易", "萧逸", "卧龙生",
                "司马翎", "诸葛青云", "还珠楼主", "王度庐", "平江不肖生"]
WUXIA_TITLE = ["射雕", "神雕", "倚天", "天龙八部", "笑傲江湖", "鹿鼎记", "碧血剑",
               "连城诀", "侠客行", "书剑恩仇录", "飞狐外传", "雪上飞狐", "陆小凤",
               "楚留香", "绝代双骄", "多情剑客", "七种武器", "边城浪子", "萍踪侠影"]

BIO = ["回忆录", "自传", "自述", "口述", "传记", "年谱", "日记", "访谈录",
       "的一生", "评传", "画传", "纪实"]

CLASSIC = ["红楼梦", "三国演义", "西游记", "水浒传", "聊斋", "儒林外史", "金瓶梅",
           "封神演义", "镜花缘", "三言二拍", "喻世明言", "警世通言", "醒世恒言",
           "初刻拍案惊奇", "二刻拍案惊奇", "世说新语", "搜神记", "阅微草堂",
           "古文观止", "诗经", "楚辞", "论语", "庄子", "史记", "资治通鉴",
           "菜根谭", "围炉夜话", "小窗幽记", "幽梦影", "浮生六记"]

FOREIGN_TITLE = ["百年孤独", "傲慢与偏见", "巴黎圣母院", "悲惨世界", "战争与和平",
                 "安娜·卡列尼娜", "复活", "罪与罚", "卡拉马佐夫", "死魂灵",
                 "静静的顿河", "钢铁是怎样炼成的", "童年", "在人间", "我的大学",
                 "老人与海", "永别了武器", "丧钟为谁而鸣", "了不起的盖茨比",
                 "麦田里的守望者", "第二十二条军规", "catch", "飘", "乱世佳人",
                 "简爱", "呼啸山庄", "理智与情感", "爱玛", "苔丝", "无名的裘德",
                 "大卫·科波菲尔", "雾都孤儿", "双城记", "艰难时世", "远大前程",
                 "鲁滨逊", "格列佛", "堂吉诃德", "十日谈", "神曲", "荷马史诗",
                 "伊利亚特", "奥德赛", "变形记", "城堡", "审判", "局外人", "鼠疫",
                 "恶心", "存在与虚无", "查拉图斯特拉", "苏鲁支", "偶像的黄昏",
                 "乌合之众", "娱乐至死", "国富论", "资本论", "君主论", "社会契约论",
                 "爱弥儿", "忏悔录", "瓦尔登湖", "飞鸟集", "草叶集", "恶之花",
                 "荒原", "神曲", "百年孤独", "霍乱时期的爱情", "追忆似水年华",
                 "尤利西斯", "到灯塔去", "达洛维夫人", "一个人的房间",
                 "铁皮鼓", "好兵帅克", "好兵帅克历险记", "癌症楼", "日瓦戈医生",
                 "古拉格群岛", "生活与命运", "静静的顿河", "这里的黎明静悄悄",
                 "安徒生", "格林童话", "一千零一夜", "伊索寓言", "小王子",
                 "昆虫记", "海底两万里", "八十天环游地球", "神秘岛", "格兰特船长的儿女",
                 "童年·在人间·我的大学", "母亲", "青年近卫军", "铁流", "毁灭"]

CN_MODERN = ["余华", "莫言", "王小波", "苏童", "迟子建", "王安忆", "贾平凹", "刘震云",
             "严歌苓", "三毛", "张爱玲", "老舍", "巴金", "沈从文", "萧红", "钱钟书",
             "路遥", "陈忠实", "阿城", "王朔", "毕飞宇", "格非", "麦家", "刘慈欣",
             "杨绛", "史铁生", "周国平", "龙应台", "白先勇", "林语堂", "梁实秋",
             "汪曾祺", "铁凝", "韩少功", "张承志", "池莉", "方方", "刘醒龙",
             "鲁迅", "胡适", "周作人", "冯骥才", "丰子恺", "季羡林", "南怀瑾",
             "北岛", "顾城", "海子", "舒婷", "席慕蓉", "冰心", "丁玲", "茅盾",
             "曹禺", "朱自清", "郁达夫", "徐志摩", "许地山", "叶圣陶", "张恨水"]

TOOL = ["心理学", "经济学", "哲学", "社会学", "人类学", "管理学", "营销", "投资",
        "金融", "会计", "法律", "医学", "教育", "写作", "翻译", "统计学",
        "物理学", "化学", "生物学", "数学", "天文学", "地理", "历史学",
        "认知", "思维", "效率", "沟通", "谈判", "领导力", "职场", "创业"]

FOREIGN_NAME = re.compile(r"[\u4e00-\u9fff]{2,4}·[\u4e00-\u9fff]{2,6}")
PUBINFO = re.compile(r"(图书在版编目|ISBN|出版社|译者|译序|责任编辑|版权页|"
                     r"CIP\s*数据|印次|开本|字数[:：]\s*\d+)")
CHAP_HUI = re.compile(r"第[一二三四五六七八九十百千零两0-9]{1,5}回")
WENYAN = ["之乎者也", "曰", "矣", "焉", "哉", "兮", "吾", "汝", "尔等"]
NATIONALITY = re.compile(r"[\[\(（【]\s*(美|英|法|德|俄|苏|日|意|西班牙|爱尔兰|奥地利|"
                         r"波兰|捷克|哥伦比亚|阿根廷|智利|秘鲁|墨西哥|加拿大|澳大利亚|"
                         r"印度|土耳其|希腊|挪威|瑞典|丹麦|荷兰|比利时|葡萄牙|以色列|"
                         r"南非|尼日利亚|埃及|巴西|古巴|瑞士|匈牙利|罗马尼亚)\s*[\]\)）】]")


def _han(t):
    return sum(1 for c in t if "\u4e00" <= c <= "\u9fff")


def classify_book(text, stem=""):
    """返回 (cat, conf, ev)。cat 是 7 大类之一，conf ∈ strong / weak / none。"""
    head = text[:120000]
    if _han(head) < 200:
        return "未分类", "none", "too_few_chars"

    # 1) 武侠
    for w in WUXIA_AUTHOR:
        if w in stem or w in head[:5000]:
            return "武侠与仙侠", "strong", f"author:{w}"
    for w in WUXIA_TITLE:
        if w in stem:
            return "武侠与仙侠", "strong", f"title:{w}"

    # 2) 传记纪实
    for w in BIO:
        if w in stem:
            return "人物传记与纪实", "strong", f"bio:{w}"

    # 3) 中国古典
    for w in CLASSIC:
        if w in stem:
            return "中国古典文学", "strong", f"classic:{w}"
    hui = len(CHAP_HUI.findall(head[:60000]))
    wy = sum(head.count(w) for w in WENYAN)
    if hui >= 3 and wy >= 30:
        return "中国古典文学", "strong", f"章回{hui} 文言{wy}"

    # 4) 外国文学
    for w in FOREIGN_TITLE:
        if w in stem:
            return "外国文学经典", "strong", f"foreign_title:{w}"
    if NATIONALITY.search(stem):
        return "外国文学经典", "strong", "nationality_mark"
    names = len(set(FOREIGN_NAME.findall(head[:60000])))
    pub = len(PUBINFO.findall(head[:20000]))
    if pub >= 2 and names >= 3:
        return "外国文学经典", "strong", f"pubinfo{pub} 译名{names}"
    if names >= 8:
        return "外国文学经典", "strong", f"译名{names}"
    if pub >= 3 and names >= 1:
        return "外国文学经典", "weak", f"pubinfo{pub} 译名{names}"

    # 5) 中国现代文学
    for w in CN_MODERN:
        if w in stem or w in head[:4000]:
            return "中国现代文学", "strong", f"author:{w}"

    # 6) 工具书与杂项
    hits = [w for w in TOOL if w in head[:40000]]
    if len(hits) >= 3:
        return "工具书与杂项", "strong", f"tool:{len(hits)}词"

    # 兜底：有出版信息但译名不足，多半是中国现当代作品
    if pub >= 1:
        return "中国现代文学", "weak", f"pubinfo{pub}"
    if names >= 3:
        return "外国文学经典", "weak", f"译名{names}"
    return "未分类", "none", "no_signal"


if __name__ == "__main__":
    import sys
    if "-h" in sys.argv or "--help" in sys.argv:
        print("用法: python classify_pub_books.py 正文文件.txt [书名]\n"
              "只做内容判据；有元数据时请用 classify_books_meta.py（元数据更可靠）")
        raise SystemExit(0)
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) > 1:
        path = sys.argv[1]
        stem = sys.argv[2] if len(sys.argv) > 2 else os.path.splitext(os.path.basename(path))[0]
        with io.open(path, encoding="utf-8", errors="replace") as fh:
            print(classify_book(fh.read(200000), stem))
    else:
        print(classify_book("第一章 话说天下大势，分久必合，合久必分。曰：吾乃常山赵子龙。",
                            "三国演义"))
