"""垃圾私聊过滤:命中则进专用隔离复查话题,不建用户话题。

规则来源(公开项目,本地改编):
- Teleshield (https://github.com/C92D58/Teleshield) teleshield/patterns.py:
  三级正则 + 叠加计分(严重 3 分/中危 2 分/弱信号 1 分,>=3 分判垃圾)。
- Tg-Ad-RegEx (https://github.com/AzurLab/Tg-Ad-RegEx):
  双关键词规则(关键词1 + 关键词2 同时命中才判垃圾)+ 单关键词规则。

合并版(2026-12-01):在朋友版词表基础上,并入 xxzhil 版 relay.py 的
ad_score 补充模式(群发/贷款/包赚/空投/日结/开户/推广/低价/飞机等),
以及行为信号(邀约链接、普通链接、频道转发、新陌生人索联、eth 词界)。
匹配前做轻量归一化:去掉空白、零宽字符和常见分隔符,专治空格/符号拆词绕过。
纯函数、零 I/O,可独立测试。
"""

import re

# 广告判定阈值(分):ad_score 打分 >= 此值判疑似广告,进隔离复查话题。
AD_THRESHOLD = 3

# ─── Teleshield 三级正则(繁简并收) ───
SEVERE_PATTERNS = [
    r"加.{0,4}?微信|加[\s\-]*[LlvVxX]|vx[:：\s]|[LlvVxX][\s\-]*信",
    r"色情|A片|成人|裸聊",
    r"約炮|约炮|援交|包養|包养",
    r"賭博|赌博|博彩|賭場|赌场|賭球",
    r"六合彩|開獎|开奖|下注|投注|casino|betting",
    r"兼職|兼职|刷單|刷单",
    # 博彩拉新/出款话术(2026-11-14 漏网实战补充:“新人体验金可提现!”)
    r"体验金|體驗金|彩金|试玩金|試玩金|首存|首充",
    r"日入|月入|日赚|躺賺|躺赚|被動收入|在家工作|在家赚钱|輕鬆賺|轻松赚",
    r"裸貸|裸贷|借貸|套現|套现|跑分|洗錢",
    # 账号买卖(2026-11-19 漏网实战补充:ToDo 条目“买号到行家”“出海账号交易”)
    # 2026-12-02 补充:号商广告用“点号”代指账号(“点号0在线”),一并收进。
    r"买号|卖号|买號|賣號|账号交易|帳號交易|点号|點號",
    # 自动私信广告号(2026-11-25 漏网实战补充:“当前账号是自动私信号无法回复”)
    r"自动私信号|自動私信號|自动私信.{0,6}无法回复|自動私信.{0,6}無法回覆",
    # 群监控机器人报告(2026-11-26 漏网实战补充:“🔔拦截触发”监控报告私聊)
    r"拦截触发|攔截觸發",
    # 合并版补充(xxhil 版 ad_score 的严重模式,朋友版未收):
    r"色聊|包夜",
    r"六合|彩票|赌球",
    r"刷手",
    r"日賺|月赚",
    r"贷款|貸款|借钱|借錢|周转|週轉",
    r"号商|號商",
    r"群触发发|群觸發發|群发|群發",
]

MODERATE_PATTERNS = [
    r"投資|投资|理財|理财",
    r"帶單|带单|跟單|跟单|量化",
    r"穩賺|稳赚|穩健|高回報|高收益|高回报",
    # 币圈/合约拉群类(2026-11-13 漏网实战补充:币圈合约俱乐部引流广告)
    # 2026-11-16 修正:裸 "eth" 误杀正常英文("separate thing" 去空格后含 eth),
    # 改为全词 ethereum;裸 eth 改走 is_spam 里原始文本的词界检查
    r"币圈|幣圈|合约|炒币|加密貨幣|加密货币|虛擬貨幣|虚拟货币|比特币|比特幣|以太坊|ethereum|btc",
    r"返佣|返傭|策略单|策略單|实盘|實盤|喊单|喊單|报单|報單",
    r"进群|入群|加群|进俱乐部|入會|入会",
    r"出售|售卖|批發|批发|代購|代购",
    r"代發|代发|供應商|出貨|庫存甩賣|清倉|清仓",
    r"註冊送|注册送",
    r"免費領|免费领",
    r"提现|提現|提款|出款|返水|流水|打码|打碼",
    # 账号恐吓类诈骗(2026-11-19 漏网实战补充:ToDo 清单“风险频繁触发…免除31小时停用”)
    # 2026-12-02 补充:号商广告“全平台账号封禁|解封”,封禁与封号同义。
    r"停用|封号|封禁",
    r"自助处理",
    r"风险.{0,3}触发",
    r"账号异常|賬號異常",
    # 赌博邀约/资源兜售(2026-11-19 漏网实战补充:ToDo“富力德州邀请函”、私聊“资源++ 有需要吗?”)
    r"德州",
    r"邀请函|邀請函",
    r"资源\s*\+{1,}",
    r"有需要",
    # 加密货币兑换(2026-11-19 漏网实战补充:ToDo 条目“0.01TRX转U”)
    r"trx",
    r"转\s*u",
    # 飞机号买卖(2026-11-25 漏网实战补充:“飞机号 VPN需要吗老板需要联系客服”)
    r"飞机号|飛機號",
    # 群监控机器人报告(2026-11-26 漏网实战补充:协议号/酌情屏蔽)
    r"协议号|協議號",
    r"酌情屏蔽",
    # TG群发工具广告(2026-11-26 漏网实战补充:“TG 群发器+过验证神器 全球TG号”)
    r"群发器|群發器",
    r"过验证|過驗證",
    r"紅包|禮金|優惠碼|优惠码|推廣碼|推广码",
    r"點贊|点赞|刷粉|刷讚|刷赞|漲粉|涨粉",
    r"關注|关注",
    # 2026-11-16 修正:promotion(?!al),避免 "promotional" 被当成 promotion 误杀
    r"promote|promotion(?!al)|advertisement|sponsor",
    r"earn\s*money|passive\s*income",
    r"work\s*from\s*home",
    r"free\s*crypto|free\s*bitcoin",
    r"airdrop|giveaway",
    r"limited\s*offer|buy\s*now",
    r"discount\s*\d{2,}%|\d{2,}%\s*off",
    # 合并版补充(xxhil 版 ad_score 的中危模式,朋友版未收):
    r"包赚|包賺",
    r"空投|返利|返现|返現|佣金|领红包|領紅包",
    r"日结|日結|周结|秒到账|秒到帳",
    r"开户|開戶|代理|加盟|招商",
]

LOW_PATTERNS = [
    # 2026-11-16 修正:裸 "tg" 模式已移除——归一化去空格后 "not get" 会拼成 "tg" 误杀;
    # tg 联系方式改走 is_spam 里原始文本的词界检查
    r"(?:https?://)?t\.me/",
    r"@\w{4,}",
    # 广告客服引流(2026-11-25 漏网实战补充;单独命中只计 1 分,不误杀正常咨询)
    r"联系客服|聯繫客服",
    r"疑似小号|疑似小號|疑似同行",
    r"click\s*(here|this\s*link|the\s*link)",
    # 合并版补充(xxhil 版 ad_score 的弱信号模式,朋友版未收):
    r"推广|推廣|广告|廣告|引流",
    # 2026-12-02 补充:号商广告话术“包您满意靠谱”,单独命中只计 1 分。
    r"包您满意|包滿意|包满意",
    r"优惠|優惠|福利|拉群|拼单|拼單|砍价|砍價|助力|免单|免單",
    r"低价|低價",
    r"飞机|飛機|纸飞机|紙飛機",
]

# ─── Tg-Ad-RegEx 双关键词(两组同时命中才判垃圾) ───
DUAL_KW1 = (
    "广告|服务器|cdn|阿里云|腾讯云|高防|vps|独服|杜甫|引流|吸粉|增粉|加粉|关注|点赞|评论|电销|股民|资源|数据|博彩|亚博|棋牌|bc|菠菜|狗推|人事|兼职|招聘|招募|招代理|微信号|企业微信|QQ号|公众号|陌陌号|暗网|黑产|灰产|支付|四件套|黑卡|银行卡|对公|账户|公户|个户|私户|代收|代付|洗钱|资金|转账|usdt|套现|换汇|贷款|网贷|送货|跑分|卡商|卡王|查人|定位|开房|查档|社工|苹果签名|iOS签名|企业签名|莆田|手表|高仿|水鬼|租房|房源|代购|代发|出售|售卖|清仓|币圈|合约|返佣|体验金|彩金|首存|红包|封禁|账号|信誉|全平台"
).split("|")

DUAL_KW2 = (
    "出|售|卖|收|咨询|点我|加我|点头像|dd|滴滴|私|v信|加v|+v|vx|真人|实名|认证|解封|担保|专业|实力|高端|专供|供应|大量|批发|现货|货源|安排|菲|全新|一手|二手|团队|工作室|进群|入群|加群|提现|提款"
).split("|")
# 2026-12-02 补充(号商“全平台账号封禁|解封”广告,配 DUAL_KW2 的解封/专业/担保):
# 封禁、账号、信誉、全平台进 DUAL_KW1。注意“账号”较宽泛:账号+出(如“账号出问题了”)
# 也会命中双关键词进隔离复查,属双关键词系统原有宽松设计的延伸,非自动拉黑。

# ─── 合并版补充:xxhil 版 ad_score 的双关键词对 / 单关键词 / 行为信号 ───
# 双关键词对:两个词同时出现才计 2 分(比上面的两组列表更精确)。
DUAL_KEYWORD_PAIRS = [
    ("免费", "领"), ("免费", "送"), ("点击", "链接"), ("扫码", "添加"),
    ("注册", "送"), ("邀请", "奖励"), ("拉人", "奖励"),
    ("限时", "免费"), ("关注", "领"),
]
# 单关键词:单个出现即计 2 分。
SINGLE_KEYWORDS = ["菠菜", "棋牌", "捕鱼", "百家乐", "炸金花"]

LINK_RE = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.I)
INVITE_RE = re.compile(r"t\.me/\+", re.I)
CONTACT_SOLICIT_RE = re.compile(r"(加我|加微|微信号|私我|私聊我)")
ETH_WORD_RE = re.compile(r"\beth\b", re.I)

# 2026-12-01 漏网补充:广告用 \u2060(WORD JOINER)拆"红包"绕过,原字符类没收它;
# 一并收 \u2061-\u2064、软连字符 \u00ad、蒙古元音分隔符 \u180e 等不可见字符。
_SEPARATORS = re.compile("[\u00a0\\s\\-_·•|\u200b-\u200f\ufeff\u2060-\u2064\u00ad\u180e]+")


def normalize(text):
    """去掉空白/零宽/分隔符并小写,专治拆词绕过;保留点号斜杠以免破坏 t.me 等模式。"""
    if not text:
        return ""
    return _SEPARATORS.sub("", text).lower()


def _tier_hits(norm, raw):
    """三级正则逐条匹配(归一化文本和原文都试,同一条只计一次),返回 (分数, 原因列表)。"""
    score = 0
    reasons = []
    for patterns, pts, label in (
        (SEVERE_PATTERNS, 3, "严重"),
        (MODERATE_PATTERNS, 2, "中危"),
        (LOW_PATTERNS, 1, "弱信号"),
    ):
        for pat in patterns:
            try:
                hit = re.search(pat, norm) or re.search(pat, raw)
            except re.error:
                continue
            if hit:
                score += pts
                reasons.append(f"{label}:{hit.group(0)[:12]}")
    return score, reasons


def _dual_pair(norm):
    """DUAL_KW1/DUAL_KW2 双关键词:返回首个同时命中的 (一组词, 二组词),无则 None。"""
    if not norm:
        return None
    hit1 = next((kw for kw in DUAL_KW1 if kw.lower() in norm), None)
    if hit1 is None:
        return None
    hit2 = next((kw for kw in DUAL_KW2 if kw.lower() in norm), None)
    if hit2 is None:
        return None
    return hit1, hit2


def ad_score(message, is_new_stranger):
    """给一条陌生人私聊打广告分,返回 (分数, 原因列表)。
    三级正则 + DUAL_KW1/DUAL_KW2 双关键词(命中 +3) + 双关键词对/单关键词
    + 链接与行为信号 + 新陌生人首条纯媒体(+1) 叠加,>=AD_THRESHOLD 判疑似广告。
    message 是 Telethon 消息对象(取 text/media/forward);is_new_stranger 为
    True 时首条即求加联系方式另计 1 分。原因最多返回 8 条。"""
    raw = (getattr(message, "text", None) or "")
    text = raw.strip()
    if not text and not getattr(message, "media", None):
        return 0, []
    norm = normalize(raw)
    score, reasons = _tier_hits(norm, raw)
    # 双关键词(复用 DUAL_KW1/DUAL_KW2 判断):此前 ad_score 从不查
    # 这两组词,导致“出U换汇/代收代付/高仿/出售USDT/招代理”类广告 0-2 分漏网。
    # 双关键词是独立的垃圾信号,故计 3 分(与一条严重正则同分)。
    pair = _dual_pair(norm)
    if pair:
        score += 3
        reasons.append(f"双关键词:{pair[0]}+{pair[1]}")
    for a, b in DUAL_KEYWORD_PAIRS:
        if a in norm and b in norm:
            score += 2
            reasons.append(f"双关键词:{a}+{b}")
    for kw in SINGLE_KEYWORDS:
        if kw in norm:
            score += 2
            reasons.append(f"单关键词:{kw}")
    if ETH_WORD_RE.search(raw):
        score += 2
        reasons.append("eth(词界)")
    if INVITE_RE.search(raw):
        score += 2
        reasons.append("t.me 邀请链接")
    elif LINK_RE.search(raw):
        score += 1
        reasons.append("含链接")
    fwd = getattr(message, "forward", None)
    if fwd is not None:
        fid = getattr(fwd, "from_id", None)
        if fid is not None and hasattr(fid, "channel_id"):
            score += 1
            reasons.append("转发自频道")
    if is_new_stranger and CONTACT_SOLICIT_RE.search(raw):
        score += 1
        reasons.append("新陌生人首条即求加联系方式")
    # 新陌生人首条纯媒体(无文字图片/贴纸):保守记 1 分,单独不触发隔离;
    # 带说明的图走上面的文字打分,不重复计。老陌生人发图不计(正常聊天)。
    if is_new_stranger and not text and getattr(message, "media", None):
        score += 1
        reasons.append("新陌生人首条纯媒体")
    return score, reasons[:8]
