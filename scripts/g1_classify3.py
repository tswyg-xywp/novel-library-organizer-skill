# -*- coding: utf-8 -*-
"""G1 批次分类器 v3：针对 203 本人工核对暴露的 51 个错误逐条修。

v2 -> v3 的七处改动，每一处都对应实测错误
----------------------------------------------------
1. 耽美判定重写。v2 用 `ds>=2` / `dw>=6` 就定类，导致 17 本非耽美被吞：
   《宫斗》(weak:6)、《你有天眼不去赌石》(weak:6)、《打火机与公主裙》(weak:6)、
   《万族之劫》(weak:7)、《末世：开局抽到无限增幅》(ds:22)。
   新判据要求「结构性男男证据」（双男主/攻受/夫夫/男妻），
   且 Alpha/Omega/ABO 降级为**设定词**——ABO 设定男女皆有，单靠它不能定耽美。

2. 新增 GB/女攻排除。《他怀了怪物的蛋[GB]》《穿成军校里的omega之后》(男A女O)
   是男女向，v2 因 ABO 高频被判耽美。

3. IP 同人加两道闸。v2 把《诡秘之主（精校版全本）》判成"诡秘"同人——原著被吞。
   现在「之」后接 主/前/后/上/下… 这类字视为书名词的一部分；
   文件名带 精校/校对/全本/原著 且 IP 在书名开头时，判定为原著。

4. 历史 与 言情 松绑。v2 的 `hist>=rom*1.5` 让清穿文《清太子有额娘后》
   (inst:68 rom:223) 判成历史军事。现在加 rom 上限，并把言情词拆成
   核心（宫闱婚嫁制度）与软词（甜宠/追妻），核心词才参与主要判定。

5. 言情要求 ≥3 个不同核心词，且要压过历史强词。男频架空权谋
   《我一个庶子，权倾天下》不再因"赐婚/庶出"被判言情。

6. 科幻剔除通用词（人工智能/机器人/量子/银河/克隆人），门槛提到 40 次 × 3 词。
   《你管这叫创业？》(scifi:70) 不再被判科幻。

7. 书名分类前缀（《玄幻：新婚第一天…》）直接采纳，境界门槛提到 15 次 × 4 词，
   挡掉《最强欧布猛斯王》(3 词) 与《房间求生》(14 次) 这类零散命中。

8. 分类体系改为 9 类：「耽美同人」拆成「耽美」与「同人衍生」。
   BL 文（主受/双男主/信息素）与男频 IP 衍生（火影/宝可梦/原神/奥特曼）
   按受众完全是两类，混在一格目录没法用。

9. 判不出来的书不再返回"未分类"，而是给"最佳猜测 + conf=low"，
   入库落 _inbox/<猜测类>/ 由人工按目录批量确认。只有彻底无信号才返回"未分类"。

设计取舍不变：准确率优先于覆盖率，判不准一律进未分类。
"""
import re
import collections

# ---------- 1. 官方标签映射 ----------
STATUS_TAGS = {"完本", "完结", "连载", "签约", "上架", "vip", "免费", "收费", "精品",
               "推荐", "强推", "热销", "新书", "月票", "打赏", "首发", "独家", "番外",
               "全本", "已完结", "连载中", "包月", "单订"}

TAG_MAP = {
    "玄幻": "玄幻奇幻", "东方玄幻": "玄幻奇幻", "异世大陆": "玄幻奇幻",
    "异界大陆": "玄幻奇幻", "奇幻": "玄幻奇幻", "玄幻脑洞": "玄幻奇幻",
    "剑与魔法": "玄幻奇幻", "史诗奇幻": "玄幻奇幻", "现代魔法": "玄幻奇幻",
    "西方奇幻": "玄幻奇幻", "亡灵": "玄幻奇幻",
    "仙侠": "仙侠武侠", "修真": "仙侠武侠", "仙侠修真": "仙侠武侠",
    "古典仙侠": "仙侠武侠", "现代修真": "仙侠武侠", "武侠": "仙侠武侠",
    "传统武侠": "仙侠武侠", "国术": "仙侠武侠", "江湖": "仙侠武侠",
    "洪荒": "仙侠武侠", "修真文明": "仙侠武侠",
    "历史": "历史军事", "架空历史": "历史军事", "历史军事": "历史军事",
    "两宋元明": "历史军事", "秦汉三国": "历史军事", "清史民国": "历史军事",
    "上古先秦": "历史军事", "隋唐": "历史军事", "军事": "历史军事",
    "战争": "历史军事", "谍战": "历史军事", "抗战": "历史军事",
    "铁血": "历史军事", "军旅": "历史军事",
    "科幻": "科幻灵异悬疑", "星际": "科幻灵异悬疑", "末世": "科幻灵异悬疑",
    "未来世界": "科幻灵异悬疑", "机甲": "科幻灵异悬疑", "时空穿梭": "科幻灵异悬疑",
    "悬疑": "科幻灵异悬疑", "灵异": "科幻灵异悬疑", "惊悚": "科幻灵异悬疑",
    "恐怖": "科幻灵异悬疑", "侦探": "科幻灵异悬疑", "推理": "科幻灵异悬疑",
    "盗墓": "科幻灵异悬疑", "诡异": "科幻灵异悬疑", "克苏鲁": "科幻灵异悬疑",
    "无限流": "科幻灵异悬疑", "末世危机": "科幻灵异悬疑", "异术超能": "科幻灵异悬疑",
    "竞技": "竞技", "体育": "竞技", "游戏": "竞技", "电子竞技": "竞技",
    "篮球": "竞技", "足球": "竞技", "网球": "竞技", "棋牌": "竞技",
    "游戏竞技": "竞技", "虚拟网游": "竞技", "网游": "竞技",
    # 耽美 与 同人衍生 必须分开：前者是 BL 文，后者是男频 IP 衍生（火影/宝可梦/原神）。
    # 按受众和找书习惯完全是两个东西，混在一格会让目录没法用。
    "耽美": "耽美", "纯爱": "耽美", "BL": "耽美",
    "主受": "耽美", "主攻": "耽美", "双男主": "耽美",
    "同人": "同人衍生", "衍生": "同人衍生", "动漫衍生": "同人衍生",
    "影视衍生": "同人衍生", "二次元": "同人衍生", "综漫": "同人衍生",
    "男频衍生": "同人衍生", "女频衍生": "同人衍生", "同人衍生": "同人衍生",
    "网王": "同人衍生", "咒回": "同人衍生", "少年漫": "同人衍生",
    "火影": "同人衍生", "海贼": "同人衍生", "原神": "同人衍生",
    "综影视": "同人衍生", "综漫同人": "同人衍生", "东方玄幻同人": "同人衍生",
    "百合": "言情宫斗",
    "言情": "言情宫斗", "古言": "言情宫斗", "现言": "言情宫斗",
    "幻言": "言情宫斗", "宅斗": "言情宫斗", "宫斗": "言情宫斗",
    "宫闱": "言情宫斗", "古代言情": "言情宫斗", "现代言情": "言情宫斗",
    "婚恋": "言情宫斗", "豪门世家": "言情宫斗", "种田文": "言情宫斗",
    "甜宠": "言情宫斗", "虐恋": "言情宫斗", "青春疼痛": "言情宫斗",
    "都市": "都市青春", "都市异能": "都市青春", "都市脑洞": "都市青春",
    "都市生活": "都市青春", "青春": "都市青春", "校园": "都市青春",
    "轻小说": "都市青春", "娱乐明星": "都市青春", "商战职场": "都市青春",
    "社会乡土": "都市青春", "青春校园": "都市青春",
}

# ---------- 2. 境界体系 ----------
XIANXIA_REALM = ["炼气", "筑基", "金丹", "元婴", "化神", "炼虚", "大乘",
                 "渡劫", "飞升", "灵根", "剑修", "道侣", "天劫", "雷劫",
                 "紫府", "识海", "真元", "仙门", "仙人", "仙界", "仙尊", "修真",
                 "御剑", "飞剑", "金丹期", "元婴期", "散仙", "地仙", "天仙"]
XUANHUAN_REALM = ["斗气", "斗者", "斗师", "大斗师", "斗灵", "斗王", "斗皇", "斗宗",
                  "斗尊", "斗圣", "斗帝", "魂环", "魂力", "魂兽", "武魂", "魂师",
                  "魂圣", "魂斗罗", "封号斗罗", "苦海", "命泉", "神桥", "彼岸",
                  "道宫", "四极", "化龙", "仙台",
                  "神格", "位面", "魔法师", "魔导师", "精灵", "矮人", "兽人", "龙族",
                  "魔兽", "妖兽", "圣域", "神魔", "法则之力", "血脉觉醒"]
# 行星级/恒星级/域主/界主 已移入 SCIFI_HARD —— 《吞噬星空》用这套体系，
# 它是标准科幻（星际），放在玄幻境界表里会把它判成玄幻。

# ---------- 3. 耽美证据分级 ----------
# 结构性男男证据：分两档。
#   SAFE：几乎不可能在非 BL 文本里出现（"腹黑攻""傲娇受""男妻""双男主"）。
#   RISKY：「攻受」「夫夫」「换攻」以及带上下文的正则——战斗文里的"强攻"、
#         "男女主受挫"都会命中，只能作辅助，不能单独定类。
# 实测：《星战：我的战舰能变形》命中 攻受1+换攻1+主攻2，是战斗描写；
#      《替嫁假夫郎》命中 腹黑攻+傲娇受 各 1 次，是真 BL。
DANMEI_SAFE = ["双男主", "男妻", "男妾", "渣攻", "忠犬攻", "腹黑攻", "年下攻",
               "深情攻", "妖孽受", "傲娇受", "清冷受", "疯批受", "美人受",
               "娇气受", "双洁", "主角攻", "主角受"]
DANMEI_RISKY = ["攻受", "夫夫"]
DANMEI_BL_REGEX = [
    re.compile(r"(?<![男次])主受(?!挫|到|伤|益|害|损|不了|了)"),
    re.compile(r"(?<![男次])主攻(?!击|打|方|向)"),
]
# ABO 设定词：男女向 ABO 同样高频，**不能单独定耽美**。
# 《他怀了怪物的蛋[GB]》Alpha 命中 443 次但它是 GB 男女向。
DANMEI_SETTING = ["Alpha", "Omega", "alpha", "omega", "ABO", "abo", "Enigma",
                  "beta", "Beta"]
# 书名里的 BL 命名习惯：虐文受 / 小娇妻(男) / 渣攻 …
DANMEI_NAME_PAT = re.compile(
    r"(虐文|傲娇|清冷|疯批|渣|忠犬|腹黑|病娇|美人|娇气|妖孽|年下|白切黑)(受|攻)"
    r"|^(男妻|夫夫|双男主)")
DANMEI_STEM_MARK = re.compile(r"(?i)\bBL\b|耽美|双男主|主受|主攻|纯爱|原耽")
# GB / 女攻 排除：命中即明确不是耽美
GB_PAT = re.compile(r"\[GB\]|［GB］|GB文|女攻|女A男O|男A女O|男O女A|"
                    r"女Alpha|女主[^\n]{0,12}Alpha|女alpha|(?:^|[^A-Za-z])gb(?:[^A-Za-z]|$)")

# ---------- 4. 题材词表 ----------
HISTORY_DYNASTY = ["大明", "大唐", "大汉", "大宋", "大清", "大秦", "秦朝", "汉朝",
                   "唐朝", "宋朝", "元朝", "明朝", "清朝", "洪武", "永乐", "万历",
                   "嘉靖", "康熙", "雍正", "乾隆", "贞观", "开元", "战国",
                   "先秦", "隋唐", "两宋", "民国", "北宋", "南宋", "东晋", "西汉",
                   "东汉", "五代十国"]
HISTORY_INST = ["粮草", "铁骑", "军阵", "北伐", "征战", "边关", "起义", "招安",
                "变法", "朝贡", "锦衣卫", "东厂", "总督", "巡抚", "节度使", "藩王",
                "知府", "县令", "御史", "内阁", "首辅", "尚书", "侍郎", "科举",
                "屯田", "募兵", "军饷", "战报", "沙场", "点兵",
                "武将", "文士", "戍堡", "烽火", "天下大势"]
# 硬科幻：剔除「人工智能/机器人/量子/银河/克隆人/基因编辑」——
# 这些在都市创业文里同样高频（《你管这叫创业？》曾刷到 70 次被判科幻）。
SCIFI_HARD = ["机甲", "星际", "赛博", "太空", "外星", "飞船", "星舰", "虫族",
              "时空穿梭", "曲率", "跃迁", "太空站", "母舰", "战舰", "光年",
              "休眠舱", "基因序列", "纳米机器人",
              "行星级", "恒星级", "域主", "界主"]
SCIFI_APOC = ["末世", "废土", "丧尸", "感染", "隔离区", "幸存者", "避难所", "尸潮"]
# 灵异/怪谈/玄学：这类书正文里"直播/公司/粉丝"也很多，会被都市强词顶走，
# 必须单独给一条通道（《规则怪谈》《直播后被迫成为玄学大佬》都栽在这）。
SCIFI_SUPER = ["规则怪谈", "怪谈", "诡事", "诡异", "邪祟", "邪物", "纸扎", "算命",
               "风水", "捉鬼", "道士", "玄学", "民俗", "阴间", "还魂", "厉鬼"]

# 言情：核心词是宫闱/婚嫁制度，古言男频权谋文不会高频命中；
# 软词（甜宠/追妻/宠文）在历史文里也有，不能参与主判定。
ROMANCE_CORE = ["宫斗", "宫闱", "太后", "贵妃", "皇后", "选秀", "册封",
                "嫡福晋", "侧福晋", "侯府", "相府", "王妃", "侧妃", "正妃",
                "赐婚", "和离", "冲喜", "退婚", "宅斗", "嫡女", "庶女",
                "嫡出", "庶出", "后宅", "妾室", "通房", "主母"]
ROMANCE_SOFT = ["甜宠", "虐恋", "追妻", "青梅竹马", "互宠", "先婚后爱",
                "古言", "宠文", "娇宠", "团宠"]

STRONG = {
    "仙侠武侠": ["元婴", "金丹", "筑基", "修真", "渡劫", "飞升", "剑仙",
                 "仙尊", "炼气", "洪荒", "道友", "仙界", "灵根", "化神", "大乘",
                 "仙人", "仙门", "灵气复苏", "剑修", "道侣", "天劫", "雷劫"],
    "玄幻奇幻": ["斗气", "魂环", "武魂", "异界大陆", "神魔", "魔法师", "妖兽", "魔兽",
                 "异世大陆", "斗破", "斗罗", "斗帝", "圣域", "魔王", "龙族", "精灵",
                 "矮人", "神格", "位面", "法则之力", "天赋技能", "血脉觉醒",
                 "至尊骨", "大帝", "神王", "魔帝", "诸天万界"],
    "历史军事": ["科举", "朝堂", "知府", "县令", "御史", "内阁", "首辅", "节度使",
                 "藩王", "宦官", "粮草", "铁骑", "军阵", "北伐", "征战", "夺嫡",
                 "权谋", "锦衣卫", "东厂", "边关", "尚书", "侍郎", "总督", "巡抚",
                 "变法", "招安", "朝贡", "大明", "大唐", "汉朝", "明朝", "清朝"],
    "科幻灵异悬疑": ["机甲", "星际", "赛博", "太空", "外星", "飞船", "末世", "废土",
                     "星舰", "丧尸", "虫族", "盗墓", "古墓", "粽子", "下墓", "尸变",
                     "探案", "凶手", "命案", "法医", "刑警", "诡事", "棺材", "考古",
                     "文物", "古玩", "探险", "墓室", "陪葬", "规则怪谈", "诡秘"],
    "竞技": ["电竞", "职业选手", "训练赛", "季后赛", "总决赛", "MVP", "球场",
             "三分球", "网球", "棋局", "青训", "转会", "射手榜", "助攻", "篮板",
             "夺冠", "联赛", "对阵", "主教练"],
    "言情宫斗": ROMANCE_CORE + ROMANCE_SOFT,
    "都市青春": ["总裁", "赘婿", "神医", "兵王", "豪门", "娱乐圈", "神豪", "董事长",
                 "学区房", "商战", "职场", "影帝", "主播", "明星",
                 "金融", "校园", "同桌", "暗恋", "高考", "毕业季", "校花"],
}

TAG_LINE = re.compile(r"(?:分类|类别|类型|标签|题材)\s*[:：]\s*([^\r\n]{2,120})")
SPLIT = re.compile(r"[;；,，、|/·\s]+")
# 宽类标签：几乎每本书都有，单票不足以定类（"都市""言情""玄幻"最泛）
TAG_WIDE = {"言情宫斗", "都市青春", "玄幻奇幻", "仙侠武侠", "科幻灵异悬疑"}

KNOWN_IP = ["火影", "海贼", "龙珠", "原神", "星穹铁道", "崩坏", "奥特曼", "奥特",
            "铠甲勇士", "全职猎人", "网球王子", "咒术回战", "鬼灭", "死神",
            "名侦探柯南", "高达", "漫威", "提瓦特", "璃月", "完美世界", "还珠",
            "西游记", "红楼梦", "三国演义", "水浒", "聊斋", "封神", "宝可梦",
            "神奇宝贝", "数码宝贝", "圣斗士", "西游", "斗罗", "综漫", "盗墓",
            "蜀山", "仙剑", "古剑", "斗破", "遮天", "凡人修仙", "诡秘",
            "庆余年", "陈情令", "魔道祖师", "鲁鲁修", "实教", "超神", "星铁"]
# 逗号也算分隔符：《实教,0分开局…》《综漫，开局拿下龙王》的 IP 与书名只隔一个逗号。
IP_SEP = re.compile(r"[：:·,，]|之")
# 「人在XX」是同人标题的高频公式（人在星铁/人在璃月/人在超神/人在火影），
# 这类标题没有分隔符，靠 IP_SEP 抓不到，必须单独认。
IP_RENZAI = re.compile(r"人在\s*(星铁|星穹铁道|璃月|提瓦特|超神|火影|斗罗|原神|崩坏|"
                       r"咒术|柯南|漫威|海贼|奥特|秦时|镇魂|诡秘|仙剑|古剑)")
# 「之」后面接这些字，说明「之X」是书名词本身（诡秘之主、惊悚之梦），不是同人分隔符
IP_ZHI_EXCLUDE = set("主前后上下中外界内间际子光影心梦魂初末余极巅路歌旅战变乱劫缘恋"
                     "城海山河人生岁月时年字书事情物语声话")
# 原著修饰词：书名带这些通常是原著而非衍生（《诡秘之主（精校版全本）》）
# 注意**不能**把「作者：」算进来——用户库 95% 的文件名都带「作者：xxx」，
# 那会把所有 IP 同人（《西游：融合万族血脉…作者：梦棠花下语》）全挡掉。
IP_ORIGINAL_MARK = re.compile(r"精校|校对|全本|完本|原著|txt下载|全集")

# 书名前缀直接声明题材：《玄幻：新婚第一天，奖励至尊骨》
STEM_CAT_PREFIX = [
    (re.compile(r"^玄幻[：:]"), "玄幻奇幻"),
    (re.compile(r"^仙侠[：:]"), "仙侠武侠"),
    (re.compile(r"^都市[：:]"), "都市青春"),
    (re.compile(r"^历史[：:]"), "历史军事"),
    (re.compile(r"^科幻[：:]"), "科幻灵异悬疑"),
    (re.compile(r"^网游[：:]"), "竞技"),
    (re.compile(r"^竞技[：:]"), "竞技"),
    (re.compile(r"^言情[：:]"), "言情宫斗"),
]


def ip_derivative(stem):
    """书名像不像 IP 同人。返回 IP 名或空串。

    两道闸拦住「原著被当同人」：
      1. 书名带 精校/校对/全本/原著 且 IP 在开头 -> 原著；
      2. 「之」后接 主/前/后/上/下… -> 「之X」是书名词，不是分隔符。
         实测：《诡秘之主（精校版全本）》曾被判成"诡秘"同人。
    """
    m0 = IP_RENZAI.search(stem)
    if m0:
        return m0.group(1)
    for ip in KNOWN_IP:
        pos = stem.find(ip)
        if pos < 0:
            continue
        if pos > 0 and stem[pos - 1] in "在于把被让给到回往从向对为是与和后先":
            continue          # "在诡界封神" 不是"封神"同人
        tail = stem[pos + len(ip):]
        if not tail:
            continue
        # 闸 1：原著修饰词 + IP 在书名开头
        if pos <= 2 and IP_ORIGINAL_MARK.search(stem):
            return ""
        m = IP_SEP.search(tail)
        if not m:
            continue
        if m.group(0) == "之":
            nxt = tail[m.end():m.end() + 1]
            # 闸 2：「之」后是单字虚词/书名词 -> 不算同人分隔符
            if not nxt or nxt in IP_ZHI_EXCLUDE:
                continue
        return ip
    return ""


def tags_of(text):
    out = []
    for raw in TAG_LINE.findall(text[:8000]):
        for t in SPLIT.split(raw):
            t = t.strip().strip("《》")
            if not t or len(t) > 12:
                continue
            if t.lower() in STATUS_TAGS:
                continue
            out.append(t)
    return out


def _sample(text):
    """三段采样：头 60k + 中段 40k + 尾段 40k。

    只看开头会系统性误判：《吞噬星空》前 6 万字是校园都市，
    星际修炼在几十万字之后。
    """
    n = len(text)
    if n <= 100000:
        return text
    mid = n // 2
    return text[:60000] + text[max(0, mid - 20000):mid + 20000] + text[-40000:]


def danmei_evidence(head, stem):
    """返回 (强度, 说明)。强度 <=0 表示不判耽美。

    GB/女攻直接否决：这类作品 Alpha/Omega 一样高频，v2 因此错了 2 本。
    """
    scope = stem + "\n" + head[:4000]
    if GB_PAT.search(scope):
        return -1, "gb"
    if DANMEI_STEM_MARK.search(stem):
        return 999, "stem_mark"
    if DANMEI_NAME_PAT.search(stem):
        return 999, "stem_name"
    ns_safe = sum(1 for w in DANMEI_SAFE if w in head)
    ds_safe = sum(head.count(w) for w in DANMEI_SAFE)
    ns_risk = sum(1 for w in DANMEI_RISKY if w in head)
    ds_risk = sum(head.count(w) for w in DANMEI_RISKY)
    ds_risk += sum(len(rx.findall(head)) for rx in DANMEI_BL_REGEX)
    st = sum(head.count(w) for w in DANMEI_SETTING)
    if ns_safe >= 2:
        return ds_safe + st, f"safe{ns_safe}"
    if ns_safe >= 1 and (ds_safe >= 5 or st >= 20):
        return ds_safe + st, f"safe1:{ds_safe}/{st}"
    # 仅靠 RISKY 词时门槛要高得多，且必须有设定词配合
    if ns_risk >= 2 and ds_risk >= 6 and st >= 10:
        return ds_risk + st, f"risky{ns_risk}/{ds_risk}/{st}"
    # 无结构性证据时，靠「男性伴侣称谓」远多于女性称谓判断（《我和三个怨种前夫》）
    low = scope.lower()
    male_ref = sum(scope.count(w) for w in ("老公", "前夫", "男友", "男朋友"))
    fem_ref = sum(scope.count(w) for w in ("老婆", "前妻", "女友", "女朋友", "妻子"))
    if st >= 30 and male_ref >= 3 and male_ref >= fem_ref * 3:
        return st, f"abo_male:{male_ref}/{fem_ref}"
    # ABO 但既无男女称谓线索时，看 alpha/beta 是否成对出现：
    # 《欲壑》简介只写「神经兮兮alpha*清贫可怜坚强beta」，词频统计抓不到，只能靠共存。
    if st >= 2 and "alpha" in low and ("beta" in low or "enigma" in low) \
            and male_ref >= fem_ref:
        return st, f"abo_pair:{male_ref}/{fem_ref}"
    return 0, ""


def classify_v3(text, stem="", presampled=False):
    """返回 (cat, conf, evidence)。

    conf ∈ stem / danmei / ip / tag / realm / strong / strict / low / none。
    presampled=True 表示 text 已经是「头6w+中4w+尾4w」的三段样本，不要再采一次
    —— 否则会对 140k 的文本再切一刀，取到的"中段"根本不是书的中段。
    """

    head = text if presampled else _sample(text)

    # 0) 书名前缀声明题材：《玄幻：新婚第一天…》《仙侠：…》
    for pat, cat in STEM_CAT_PREFIX:
        if pat.search(stem):
            return cat, "stem", f"prefix:{stem[:8]}"

    # 1) 耽美 / GB
    strength, why = danmei_evidence(head, stem)
    if strength > 0:
        return "耽美", "danmei", f"{why}({strength})"
    gb_flag = (strength < 0)

    # 2) IP 同人
    ip = ip_derivative(stem)
    if ip:
        return "同人衍生", "ip", f"ip:{ip}"

    # 3) 官方标签。宽类标签（言情/都市/玄幻/仙侠/科幻）只拿到 1 票时不可信：
    #    实测《本能迷恋》《肆光》《为了卖菜开饭店》都只有 1 个"言情"标签，
    #    正文却是现代都市。这类单票留作最后兜底，不在这里直接定类。
    tags = tags_of(text)
    votes = collections.Counter()
    for t in tags:
        g = TAG_MAP.get(t)
        if g:
            votes[g] += 1
    if votes:
        # 耽美同人标签（主受/双男主/同人）是作者自己勾的，一票就够 ——
        # 《当万人嫌开始忘记以后》标签并列"豪门世家"+"主受"，按计数会输给前者。
        if votes.get("耽美", 0) >= 1:
            return "耽美", "tag", f"tag_bl:{votes['耽美']}/{len(tags)}"
        if votes.get("同人衍生", 0) >= 1:
            return "同人衍生", "tag", f"tag_th:{votes['同人衍生']}/{len(tags)}"
        cat, n = votes.most_common(1)[0]
        if n >= 2 or cat not in TAG_WIDE:
            return cat, "tag", f"tag:{n}/{len(tags)}"

    # 4) 境界体系：要求 ≥4 个不同词且 ≥15 次（v2 的 3 词 8 次太松，
    #    《房间求生》14 次、《最强欧布猛斯王》3 词都被误判）
    xw = [w for w in XIANXIA_REALM if w in head]
    hw = [w for w in XUANHUAN_REALM if w in head]
    x = sum(head.count(w) for w in xw)
    h = sum(head.count(w) for w in hw)
    if len(xw) >= 4 and x >= 15 and x >= h * 2:
        return "仙侠武侠", "realm", f"xiuxian:{len(xw)}词{x}次 vs {h}"
    if len(hw) >= 4 and h >= 15 and h >= x * 2:
        return "玄幻奇幻", "realm", f"xuanhuan:{len(hw)}词{h}次 vs {x}"

    # 5) 历史 vs 言情
    hits = [w for w in HISTORY_DYNASTY if w in head]
    dy = sum(head.count(w) for w in HISTORY_DYNASTY)
    inst = sum(head.count(w) for w in HISTORY_INST)
    rc_hits = [w for w in ROMANCE_CORE if w in head]
    rc = sum(head.count(w) for w in rc_hits)
    rs = sum(head.count(w) for w in ROMANCE_SOFT)
    rom = rc + rs
    # 5a) 历史：朝代专名 ≥3 词 + 实务词 ≥30 + 言情词不能太多（清穿文 rom 会到 200+）
    if len(hits) >= 3 and inst >= 30 and rom <= 120 and inst >= rom * 1.2:
        return "历史军事", "strong", f"dyn:{len(hits)}词{dy}次 inst:{inst} rom:{rom}"
    # 5b) 言情：核心词 ≥3 个不同 + ≥15 次，且要压过历史强词和都市强词
    #     （男频架空权谋《我一个庶子，权倾天下》靠"赐婚/庶出"会被误判；
    #       文娱文《咸鱼在文娱行业里疯狂内卷》靠"追妻/甜宠"会被误判）
    hist_strong = sum(head.count(w) for w in STRONG["历史军事"])
    urban_strong = sum(head.count(w) for w in STRONG["都市青春"])
    if (len(rc_hits) >= 3 and rc >= 15
            and rc > hist_strong * 1.5 and rc > urban_strong * 1.2):
        return "言情宫斗", "strong", (f"rom:{len(rc_hits)}词{rc}次 "
                                      f"hist:{hist_strong} urban:{urban_strong}")

    # 6) 科幻：硬词 ≥40 次且 ≥3 个不同词
    sh_hits = [w for w in SCIFI_HARD if w in head]
    sh = sum(head.count(w) for w in sh_hits)
    if sh >= 40 and len(sh_hits) >= 3:
        return "科幻灵异悬疑", "strong", f"scifi:{len(sh_hits)}词{sh}次"
    sa = sum(head.count(w) for w in SCIFI_APOC)
    if sa >= 10 and (head.count("末世") + head.count("废土") + head.count("丧尸")) >= 8:
        return "科幻灵异悬疑", "strong", f"apoc:{sa}"
    sp_hits = [w for w in SCIFI_SUPER if w in head]
    sp = sum(head.count(w) for w in sp_hits)
    if len(sp_hits) >= 3 and sp >= 25:
        return "科幻灵异悬疑", "strong", f"super:{len(sp_hits)}词{sp}次"

    # 7) 通用强词竞争。历史/言情也参与（第 5 步失败后仍有资格）
    cnt, dist = {}, {}
    for g, words in STRONG.items():
        ws = [w for w in words if w in head]
        cnt[g] = sum(head.count(w) for w in ws)
        dist[g] = len(ws)
    ranked = sorted(cnt.items(), key=lambda kv: -kv[1])
    top, topn = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if topn >= 12 and dist[top] >= 3 and topn >= second * 2.5:
        return top, "strong", f"{top}:{dist[top]}词{topn}次 vs {second}"

    # 7.5) GB（女攻男受）是男女向 ABO，耽美已排除，归言情
    if gb_flag:
        return "言情宫斗", "strict", "gb_girl_boy"

    # 8) 低置信预标注：不把书丢进"未分类"黑洞，而是给"最佳猜测 + low 标记"。
    #    入库时落 _inbox/<猜测类>/，人工按目录批量确认/拖走，比逐本读正文快得多。
    #    26 万本 × 24% 全靠逐本读是不现实的，但按目录批量否决是可行的。
    if votes:
        cat, n = votes.most_common(1)[0]
        return cat, "low", f"tag1:{n}/{len(tags)}"
    if topn >= 6 and dist[top] >= 2:
        return top, "low", f"guess:{top}:{dist[top]}词{topn}次"
    if topn >= 3:
        return top, "low", f"guess_weak:{top}:{topn}次"
    return "未分类", "none", "no_signal"
