# -*- coding: utf-8 -*-
"""
按新建议重建 E:\\wyg小说库\\版权著作&小说 目录结构。
- 01_中国古典文学 / 02_武侠与仙侠(名家) / 03_人物传记与纪实 / 04_外国文学经典 / 05_中国现代文学
- 06_网络文学(把现有17题材按映射移入)
- 07_工具书与杂项(留空脚手架)
先做 DRY_RUN 统计，确认后改 DRY_RUN=False 执行。
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import sqlite3, os, shutil, re, csv, sys

DB = r'E:\_小说整理工作区\state.sqlite'
BASE = r'E:\wyg小说库\版权著作&小说'
DRY_RUN = False  # 改为 False 才真正移动

con = sqlite3.connect(DB); cur = con.cursor()

# ---------- 抽取词表（尽量用区分度高的完整书名/作者） ----------
FOUR_CLASSIC = {
    '红楼梦': '四大名著/红楼梦', '石头记': '四大名著/红楼梦',
    '三国演义': '四大名著/三国演义', '三国志演义': '四大名著/三国演义',
    '西游记': '四大名著/西游记', '水浒传': '四大名著/水浒传',
}
CLASSIC_NOVEL = ['聊斋志异','儒林外史','镜花缘','封神演义','三言','二拍','世说新语',
    '隋唐演义','杨家将','说岳','七侠五义','三侠五义','包公','狄公','老残游记',
    '二十年目睹','官场现形记','孽海花','今古奇观','东周列国','济公','儿女英雄传',
    '品花宝鉴','喻世明言','警世通言','醒世恒言','初刻拍案','二刻拍案','白蛇传','喻世']
CANON = ['史记','资治通鉴','孟子','道德经','诗经','楚辞','山海经','古文观止',
    '周易','孙子兵法','二十四史','汉书','后汉书','三国志','左传']

# 武侠名家（仅从 武侠 题材中抽取，降低误判）
JINYONG = ['飞狐外传','雪山飞狐','连城诀','天龙八部','射雕英雄传','白马啸西风','鹿鼎记',
    '笑傲江湖','书剑恩仇录','神雕侠侣','侠客行','倚天屠龙记','碧血剑','鸳鸯刀','越女剑','袁崇焕']
GULONG = ['楚留香','陆小凤','小李飞刀','多情剑客','风云第一刀','天涯明月刀','萧十一郎',
    '流星蝴蝶剑','武林外史','大旗英雄传','浣花洗剑录','七种武器','欢乐英雄','白玉老虎',
    '三少爷的剑','圆月弯刀','绝代双骄','英雄无泪','铁血大旗','血鹦鹉','九月鹰飞','边城浪子',
    '猎鹰','午夜兰花','七星龙王','剑花烟雨江南','碧血洗银枪','大人物','飘香剑雨','剑客行','剑毒梅香']
LIANG = ['白发魔女传','七剑下天山','萍踪侠影录','云海玉弓缘','大唐游侠传','江湖三女侠',
    '冰川天女传','冰河洗剑录','侠骨丹心','联剑风云录','散花女侠','女帝奇英传','龙凤宝钗缘',
    '慧剑心魔','狂侠天骄魔女','鸣镝风云录','瀚海雄风','还剑奇情录','塞外奇侠传','剑网尘丝',
    '弹指惊雷','龙虎斗京华','草莽龙蛇传']
WEN = ['四大名捕','神州奇侠','说英雄谁是英雄','布衣神相','温柔一刀','一怒拔剑','惊艳一枪',
    '伤心小箭','朝天一棍','群龙之首','天下有敌','谈亭会','碎梦刀','大阵仗','开谢花','雪在烧',
    '叶梦色','了了','小相公']
MASTER = {'金庸全集':JINYONG,'古龙全集':GULONG,'梁羽生温瑞安等':LIANG+WEN}

# 外国作者（按作者字段匹配）
FOREIGN = {
 '日本文学':['东野圭吾','村上春树','川端康成','太宰治','芥川龙之介','渡边','夏目漱石','三岛由纪夫','大江健三郎','黑柳彻子','宫部美雪','京极夏彦','绫辻行人'],
 '俄国苏俄文学':['托尔斯泰','陀思妥耶夫斯基','高尔基','契诃夫','屠格涅夫','肖洛霍夫','帕斯捷尔纳克','果戈里','莱蒙托夫'],
 '欧美文学':['狄更斯','雨果','马尔克斯','柯南道尔','莎士比亚','海明威','毛姆','卡夫卡','加缪','简·奥斯汀','勃朗特','罗曼·罗兰','巴尔扎克','大仲马','小仲马','司汤达','左拉','莫泊桑','歌德','席勒','但丁','塞万提斯','安徒生','菲茨杰拉德','斯坦贝克','马克·吐温','杰克·伦敦','欧·亨利','帕慕克','奥尔罕','福克纳','乔伊斯','伍尔夫','王尔德'],
}
FOREIGN_ALL = {a:p for p,al in FOREIGN.items() for a in al}

# 中国现代作者
MODERN = ['鲁迅','周树人','余华','莫言','老舍','舒庆春','王小波','沈从文','巴金','茅盾',
    '钱钟书','钱锺书','张爱玲','路遥','贾平凹','王安忆','苏童','王蒙','铁凝','陈忠实',
    '史铁生','林语堂','郁达夫','郭沫若','丁玲','冰心','朱自清','萧红','汪曾祺','刘震云',
    '阿城','二月河','高阳','李碧华','三毛','亦舒','龙应台','白先勇','叶圣陶','周作人','废名','孙犁','宗璞','迟子建','麦家','格非','阎连科','韩少功','张炜','张承志','霍达','古华','周大新','李锐','残雪','北岛','顾城','海子','舒婷','食指']

# 传记安全词（仅最可靠的两种，避免网文“XX传记/实录”误判）
BIO_TOKENS = ['自传','回忆录']

# 网文标记词：标题含这些，视为网文，不走古典/传记等抽取，直接按题材入06
WEB_MARKERS = ['穿越','重生','魂穿','穿书','快穿','系统','修真','修仙','仙侠','玄幻','空间',
    '种田','豪门','总裁','末世','耽美','同人','网游','灵异','诡异','无限流','直播','废柴',
    '逆袭','庶女','王妃','弃妃','毒妃','摄政','纨绔','神医','医妃','农门','村媳','位面',
    '随身','女配','男主','反派','甜宠','虐恋','霸道','校草','暖婚','妖妃','侧妃','嫡女','冲喜']

# 06 映射
CAT06 = {
 '玄幻':'06_网络文学/玄幻奇幻',
 '仙侠':'06_网络文学/仙侠武侠',
 '武侠':'06_网络文学/仙侠武侠',
 '都市':'06_网络文学/都市青春',
 '青春':'06_网络文学/都市青春',
 '历史':'06_网络文学/历史军事',
 '军事':'06_网络文学/历史军事',
 '科幻':'06_网络文学/科幻灵异悬疑',
 '灵异':'06_网络文学/科幻灵异悬疑',
 '悬疑':'06_网络文学/科幻灵异悬疑',
 '同人':'06_网络文学/耽美同人',
 '耽美':'06_网络文学/耽美同人',
 '言情':'06_网络文学/言情宫斗',
 '未分类':'06_网络文学/未分类',
 '其他':'06_网络文学/未分类',
 '短篇':'06_网络文学/未分类',
}

def classify_target(title, author, category):
    t = title or ''
    a = (author or '').lower()
    tl = t.lower()
    # 网文标记词 -> 直接按题材入06（避免把网文误抽进古典/传记等）
    if any(m in t for m in WEB_MARKERS):
        return CAT06.get(category, '06_网络文学/未分类')
    # 01 古典
    for k, sub in FOUR_CLASSIC.items():
        if k in t:
            return '01_中国古典文学/' + sub
    for k in CLASSIC_NOVEL:
        if k in t:
            return '01_中国古典文学/古典小说'
    for k in CANON:
        if k in t:
            return '01_中国古典文学/史书国学'
    # 02 武侠名家（仅武侠题材）
    if category == '武侠':
        for master, lst in MASTER.items():
            for kw in lst:
                if kw in t:
                    return '02_武侠与仙侠/' + master
    # 04 外国（作者字段）
    for fa, p in FOREIGN_ALL.items():
        if fa.lower() in a:
            return '04_外国文学经典/' + p
    # 05 现代中国（作者字段）
    for m in MODERN:
        if m.lower() in a:
            return '05_中国现代文学/现当代名家'
    # 03 传记（标题安全词）
    for b in BIO_TOKENS:
        if b in t:
            return '03_人物传记与纪实/回忆录与纪实文学' if b in ('回忆录','实录') else '03_人物传记与纪实/历史人物传记'
    # 06 按原题材
    return CAT06.get(category, '06_网络文学/未分类')

# ---------- 干跑/执行 ----------
cur.execute('SELECT id,dst_path,title,author,category,sha256 FROM files WHERE kept=1 AND is_novel=1')
rows = cur.fetchall()
print(f'总行数(kept&novel): {len(rows)}')

# 检查是否有嵌套目录（非 题材/文件 平铺）
nested = set()
for r in rows:
    d = os.path.dirname(r[1])
    if os.path.dirname(d) != BASE:
        nested.add(d)
if nested:
    print('⚠ 发现非平铺路径:', list(nested)[:10], '...共', len(nested))

mapping = {}   # id -> new_rel (相对 BASE)
target_counts = {}
sample = {'01':[], '02':[], '03':[], '04':[], '05':[]}
for r in rows:
    rid, old_dst, title, author, category, sha = r
    new_rel = classify_target(title, author, category)
    mapping[rid] = new_rel
    target_counts[new_rel] = target_counts.get(new_rel, 0) + 1
    if new_rel.startswith('01'): sample['01'].append((title,category))
    if new_rel.startswith('02'): sample['02'].append((title,category))
    if new_rel.startswith('03'): sample['03'].append((title,category))
    if new_rel.startswith('04'): sample['04'].append((title,category))
    if new_rel.startswith('05'): sample['05'].append((title,category))

print('\n=== 目标文件夹分布 ===')
for k in sorted(target_counts):
    print(f'  {k}: {target_counts[k]}')
print('\n=== 抽取样本(前15) ===')
for key in ['01','02','03','04','05']:
    print(f'--- {key} ({len(sample[key])}本) ---')
    for t,c in sample[key][:15]:
        print(f'    [{c}] {t}')

if DRY_RUN:
    print('\n[DRY_RUN] 未执行任何移动。确认后改 DRY_RUN=False。')
    sys.exit(0)

# ---------- 执行移动 ----------
moved = 0; failed = []
for r in rows:
    rid, old_dst, title, author, category, sha = r
    new_rel = mapping[rid]
    fname = os.path.basename(old_dst)
    tdir = os.path.join(BASE, new_rel)
    os.makedirs(tdir, exist_ok=True)
    new_dst = os.path.join(tdir, fname)
    if os.path.exists(new_dst):
        base, ext = os.path.splitext(fname)
        i = 2
        while os.path.exists(new_dst):
            new_dst = os.path.join(tdir, f'{base} ({i}){ext}'); i += 1
    try:
        shutil.move(old_dst, new_dst)
        cur.execute('UPDATE files SET dst_path=? WHERE id=?', (new_dst, rid))
        moved += 1
    except Exception as e:
        failed.append((old_dst, new_dst, str(e)))
con.commit()
print(f'\n已移动: {moved}, 失败: {len(failed)}')
for f in failed[:20]:
    print('  FAIL', f)

# 删除空掉的旧题材目录
import time
time.sleep(1)
old_genres = ['言情','历史','悬疑','青春','都市','玄幻','武侠','军事','灵异','仙侠','科幻','其他','竞技','未分类','同人','短篇','耽美']
for g in old_genres:
    p = os.path.join(BASE, g)
    if os.path.isdir(p):
        try:
            if not os.listdir(p):
                os.rmdir(p); print('删空目录:', g)
            else:
                print('非空(保留):', g, os.listdir(p)[:5])
        except Exception as e:
            print('rmdir失败', g, e)

# 建立建议中列出的全部子目录（含空脚手架），确保结构完整
SCAFFOLD = [
 '01_中国古典文学/四大名著/红楼梦','01_中国古典文学/四大名著/三国演义',
 '01_中国古典文学/四大名著/西游记','01_中国古典文学/四大名著/水浒传',
 '01_中国古典文学/古典小说','01_中国古典文学/史书国学',
 '02_武侠与仙侠/金庸全集','02_武侠与仙侠/古龙全集','02_武侠与仙侠/梁羽生温瑞安等',
 '02_武侠与仙侠/现代武侠','02_武侠与仙侠/仙侠修真',
 '03_人物传记与纪实/历史人物传记','03_人物传记与纪实/现代商业政治人物',
 '03_人物传记与纪实/演艺文化名人','03_人物传记与纪实/回忆录与纪实文学',
 '04_外国文学经典/欧美文学','04_外国文学经典/日本文学','04_外国文学经典/俄国苏俄文学',
 '04_外国文学经典/其他地区文学',
 '05_中国现代文学/现当代名家',
 '06_网络文学/玄幻奇幻','06_网络文学/仙侠武侠','06_网络文学/都市青春','06_网络文学/历史军事',
 '06_网络文学/科幻灵异悬疑','06_网络文学/耽美同人','06_网络文学/言情宫斗','06_网络文学/未分类',
 '07_工具书与杂项/写作指导','07_工具书与杂项/哲学心理学社科',
]
for s in SCAFFOLD:
    os.makedirs(os.path.join(BASE, s), exist_ok=True)

# 写新 manifest
man = os.path.join(r'E:\_小说整理工作区\00_manifest', 'manifest_rebuild.csv')
with open(man, 'w', newline='', encoding='utf-8-sig') as f:
    w = csv.writer(f)
    w.writerow(['id','title','author','old_category','new_folder','new_dst','sha256'])
    for r in rows:
        rid, old_dst, title, author, category, sha = r
        w.writerow([rid, title, author, category, mapping[rid], os.path.join(BASE, mapping[rid], os.path.basename(old_dst)), sha])
print('manifest ->', man)

# 校验：磁盘文件数
disk = 0
for _ in os.walk(BASE):
    disk += 1
def count_files(base):
    n = 0
    for dp,_,fs in os.walk(base):
        n += len([x for x in fs if x.lower().endswith('.md')])
    return n
total_disk = count_files(BASE)
print(f'磁盘 .md 总数: {total_disk}, DB kept&novel: {len(rows)}, 移动数: {moved}')
