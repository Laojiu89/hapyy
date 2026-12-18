#!/usr/bin/env python3
"""
pm-relay 机器人版(单程序):一个进程里同时登录你的账号(userbot)与机器人。

分工:
  - 陌生人私聊 -> userbot 读 -> 机器人发进话题(机器人身份,引用框)
  - 你的话题回复 -> 机器人读 -> userbot 以你的名义发给对方(引用框)
  - 垃圾私聊 -> userbot 直接转发垃圾话题 + 拉黑 + 归档
  - 媒体经"转发给对方账号再重发"中转(保真),中转消息随即删除,不留痕
  - 两个客户端在同一进程内直接传话,不再走私聊协议,你看不到传话消息

配置: 优先环境变量 PM_RELAY_* (Docker 时填在 compose yaml 里);或数据目录 relay.json {group_id, api_config, bot_id, bot_username}
      可选: quarantine_topic_title(隔离话题标题,默认 "🗑 垃圾消息")、
      ad_threshold(广告判定阈值,默认 3)、ad_block_threshold(高分自动拉黑阈值,默认 6)、
      dm_enabled(默认开)、siy_enabled(默认开)、
      stranger_mode(陌生人模式:report=默认直接分流,verify=先人机验证,默认 report)、
      verify_timeout(验证等待秒数,默认 600)、verify_keyword(验证关键词,默认空=只认表情包)
      proxy(代理,本地补丁,relay.json 里配 http://HOST:PORT 或 socks5://HOST:PORT)
      数据目录 bot-token.txt(机器人 token,chmod 600)
状态: 数据目录 state3.json(topics/blocked/spam_topic/fwd_map/sent_map/quarantined/relayed/verified/initiated)
会话: relay.session(你的账号)/ bot.session(机器人)
去重记录追加到原版 relay.log,切回原版时补查不会重复转发。
逻辑层在 relay_logic.py,可热重载(改文件自动生效,或话题发 /reload),连接不断。
注意:2026-12-09 合并新增了 ctx 字段(stranger_mode/verify_timeout/verify_keyword/verified/initiated/bot_username),
    只在启动时构建,所以部署本次合并必须停服务重启,不能只热重载 relay_logic.py。
"""

import asyncio
import importlib
import importlib.util
import json
import os
import sys
import time
import types
from urllib.parse import unquote, urlsplit
from importlib.util import find_spec

from telethon import TelegramClient
from telethon.tl.functions.account import UpdateStatusRequest

BASE = os.path.dirname(os.path.abspath(__file__))
# 配置/状态/会话所在目录。Docker 部署时用 PM_RELAY_DATA_DIR 指向挂载的数据目录
# (密钥只放宿主机文件夹,不进镜像);不设时与代码同目录,兼容原来的 systemd 部署。
DATA_DIR = os.environ.get("PM_RELAY_DATA_DIR") or BASE
CONFIG_PATH = os.path.join(DATA_DIR, "relay.json")
STATE_PATH = os.path.join(DATA_DIR, "state3.json")
USER_SESSION = os.path.join(DATA_DIR, "relay")
BOT_SESSION = os.path.join(DATA_DIR, "bot")
TOKEN_PATH = os.path.join(DATA_DIR, "bot-token.txt")

DEFAULT_IGNORE = {777000, 424000}


def log(*args):
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), *args, flush=True)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def telethon_proxy(url):
    if url is None or url == "":
        return None
    try:
        if not isinstance(url, str) or any(char.isspace() for char in url):
            raise ValueError
        proxy = urlsplit(url)
        if (
            proxy.scheme not in ("http", "socks5")
            or not proxy.hostname
            or not proxy.port
            or proxy.path not in ("", "/")
            or proxy.query
            or proxy.fragment
        ):
            raise ValueError
    except ValueError:
        raise SystemExit("proxy 格式不对,只支持 http://HOST:PORT 或 socks5://HOST:PORT") from None
    if find_spec("python_socks") is None:
        raise SystemExit("走代理需要先装 python-socks[asyncio]")
    return {
        "proxy_type": proxy.scheme,
        "addr": proxy.hostname,
        "port": proxy.port,
        "username": unquote(proxy.username) if proxy.username is not None else None,
        "password": unquote(proxy.password) if proxy.password is not None else None,
        "rdns": True,
    }

cfg = load_json(CONFIG_PATH, {})

# 环境变量配置(Docker 部署时账号/代理等全部填在 compose yaml 的 environment 里,
# 一处填完,不用再维护 relay.json/api.json/bot-token.txt;env 优先于文件)。
# 支持:PM_RELAY_GROUP_ID / PM_RELAY_BOT_ID / PM_RELAY_BOT_USERNAME /
# PM_RELAY_PROXY(留空=不走代理) / PM_RELAY_STRANGER_MODE /
# PM_RELAY_VERIFY_TIMEOUT / PM_RELAY_VERIFY_KEYWORD /
# PM_RELAY_QUARANTINE_TITLE / PM_RELAY_AD_THRESHOLD /
# PM_RELAY_AD_BLOCK_THRESHOLD / PM_RELAY_DM_ENABLED / PM_RELAY_SIY_ENABLED /
# PM_RELAY_IGNORE_IDS(逗号分隔) / PM_RELAY_API_ID / PM_RELAY_API_HASH /
# PM_RELAY_BOT_TOKEN
def _env_cfg():
    def _bool(v):
        return str(v).strip().lower() in ("1", "true", "yes", "on")
    mapping = [
        ("PM_RELAY_GROUP_ID", "group_id", int),
        ("PM_RELAY_BOT_ID", "bot_id", int),
        ("PM_RELAY_BOT_USERNAME", "bot_username", str),
        ("PM_RELAY_STRANGER_MODE", "stranger_mode", str),
        ("PM_RELAY_VERIFY_TIMEOUT", "verify_timeout", int),
        ("PM_RELAY_VERIFY_KEYWORD", "verify_keyword", str),
        ("PM_RELAY_QUARANTINE_TITLE", "quarantine_topic_title", str),
        ("PM_RELAY_AD_THRESHOLD", "ad_threshold", int),
        ("PM_RELAY_AD_BLOCK_THRESHOLD", "ad_block_threshold", int),
        ("PM_RELAY_DM_ENABLED", "dm_enabled", _bool),
        ("PM_RELAY_SIY_ENABLED", "siy_enabled", _bool),
    ]
    for env_name, key, cast in mapping:
        if env_name in os.environ and os.environ[env_name] != "":
            cfg[key] = cast(os.environ[env_name])
    if "PM_RELAY_PROXY" in os.environ:
        cfg["proxy"] = os.environ["PM_RELAY_PROXY"] or None
    if os.environ.get("PM_RELAY_IGNORE_IDS"):
        cfg["ignore_ids"] = [int(x) for x in os.environ["PM_RELAY_IGNORE_IDS"].split(",") if x.strip()]


_env_cfg()
PROXY_URL = cfg.get("proxy")
TELETHON_PROXY = telethon_proxy(PROXY_URL)
GROUP_ID = cfg.get("group_id")
if not GROUP_ID:
    sys.exit("缺少 group_id(填 PM_RELAY_GROUP_ID 或 relay.json)")
BOT_ID = int(cfg.get("bot_id", 0))
if not BOT_ID:
    sys.exit("缺少 bot_id(填 PM_RELAY_BOT_ID 或 relay.json)")
BOT_USERNAME = cfg.get("bot_username", "")
if not BOT_USERNAME:
    sys.exit("缺少 bot_username(填 PM_RELAY_BOT_USERNAME 或 relay.json)")

def _api_config_path():
    """api_config 可以是绝对路径,也可以只写文件名(在数据目录里找)。
    从旧部署原样搬 relay.json 过来时,旧绝对路径在容器里不存在,
    这时自动退回数据目录下的同名文件 / api.json。"""
    configured = cfg.get("api_config") or cfg.get("mibot_config")
    candidates = []
    if configured:
        candidates.append(configured)
        candidates.append(os.path.join(DATA_DIR, os.path.basename(configured)))
    candidates += [os.path.join(DATA_DIR, "api.json"),
                   os.path.join(DATA_DIR, "tg-api.json"),
                   os.path.join(BASE, "tg-api.json")]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


mibot_cfg = load_json(_api_config_path(), {})
API_ID = os.environ.get("PM_RELAY_API_ID") or mibot_cfg.get("api_id")
API_HASH = os.environ.get("PM_RELAY_API_HASH") or mibot_cfg.get("api_hash")
if not API_ID or not API_HASH:
    sys.exit("读不到 api_id/api_hash(填 PM_RELAY_API_ID/PM_RELAY_API_HASH 或 api.json)")

BOT_TOKEN = (os.environ.get("PM_RELAY_BOT_TOKEN") or "").strip()
if not BOT_TOKEN:
    try:
        with open(TOKEN_PATH, "r", encoding="utf-8") as f:
            BOT_TOKEN = f.read().strip()
    except FileNotFoundError:
        sys.exit("缺少 bot token(填 PM_RELAY_BOT_TOKEN 或 bot-token.txt)")
if not BOT_TOKEN:
    sys.exit("bot token 是空的")

IGNORE_IDS = DEFAULT_IGNORE | set(cfg.get("ignore_ids", []))

# 合并版新增的可选配置(2026-12-01,缺省即关闭/用默认值):
# quarantine_topic_title:隔离复查话题标题,默认 "🗑 垃圾消息";
# ad_threshold:广告判定阈值(中分进隔离),默认 3 分;
# ad_block_threshold:高分自动拉黑阈值,默认 6 分(折中档,见 relay_logic.py);
# dm_enabled:是否启用 /dm 主动私聊,默认开启;
# siy_enabled:是否启用 siy 开话题,默认开启。
# 2026-12-09 合并新增的可选配置(缺省即现行行为不变):
# stranger_mode:陌生人模式,"report"=直接分流(默认),"verify"=先人机验证(发表情包或关键词才放行);
# verify_timeout:验证等待秒数,默认 600(10 分钟),超时验证消息作废、对方消息丢弃;
# verify_keyword:验证关键词,默认空(只认表情包);填了则"表情包或回复关键词"二选一。
# 2026-12-02 已删:shared_blocklist_channel(共享黑名单)、update_notify/update_repo(版本自查)、
# id_siy_enabled(.id siy),逻辑层不再读这些配置。
QUARANTINE_TITLE = cfg.get("quarantine_topic_title") or "🗑 垃圾消息"
AD_THRESHOLD = int(cfg.get("ad_threshold", 3) or 3)
AD_BLOCK_THRESHOLD = int(cfg.get("ad_block_threshold", 6) or 6)
DM_ENABLED = bool(cfg.get("dm_enabled", True))
SIY_ENABLED = bool(cfg.get("siy_enabled", True))
STRANGER_MODE = str(cfg.get("stranger_mode", "report") or "report").lower()
if STRANGER_MODE not in ("verify", "report"):
    STRANGER_MODE = "report"
VERIFY_TIMEOUT = int(cfg.get("verify_timeout", 600) or 600)
VERIFY_KEYWORD = str(cfg.get("verify_keyword") or "").strip()

state = load_json(STATE_PATH, {"topics": {}, "blocked": {}})
topics = state.setdefault("topics", {})    # str(user_id) -> topic_id
blocked = state.setdefault("blocked", {})  # str(user_id) -> {"name","at"}
fwd_map = state.setdefault("fwd_map", {})  # str(话题消息ID) -> 私聊消息ID
sent_map = state.setdefault("sent_map", {})  # str(私聊消息ID) -> 话题消息ID
titles = state.setdefault("titles", {})  # str(user_id) -> 话题当前标题,供改名同步(2026-11-25)
# 合并版新增(2026-12-01):隔离复查名单 + 本服务发进话题的消息 ID(防回环)。
quarantined = state.setdefault("quarantined", {})  # str(user_id) -> {"name","at","count","reasons","sample"}
relayed = state.setdefault("relayed", {})  # str(topic_id) -> [message_id, ...] 本服务发进话题的消息
# 合并版新增(2026-12-09):人机验证名单 + 主动私聊记录(老 state3.json 自动补齐)。
verified = state.setdefault("verified", {})  # str(user_id) -> {"at": ts} 通过人机验证的陌生人,免验证
initiated = state.setdefault("initiated", {})  # str(user_id) -> {"at": ts} 本号主动私聊过的人,免验证

user_client = TelegramClient(USER_SESSION, int(API_ID), str(API_HASH), proxy=TELETHON_PROXY)
bot_client = TelegramClient(BOT_SESSION, int(API_ID), str(API_HASH), proxy=TELETHON_PROXY)

topic_lock = asyncio.Lock()
inbound_lock = asyncio.Lock()   # 陌生人媒体中转串行
outbound_lock = asyncio.Lock()  # 媒体回复中转串行
inbound_q = asyncio.Queue()     # 机器人收到的转发媒体(陌生人 -> 话题)
outbound_q = asyncio.Queue()    # userbot 收到的转发媒体(话题 -> 对方)
skip_bot_relay = set()          # userbot 直接发进话题的消息 ID,机器人不要再转回去
BOT_PEER = None
ME_ID = None


async def _keep_offline():
    """让账号保持离线状态:脚本会话会让账号显示在线,Telegram 可能因此压掉手机私聊推送(2026-11-25)。"""
    while True:
        try:
            await user_client(UpdateStatusRequest(offline=True))
        except Exception:
            pass
        await asyncio.sleep(60)



# ---------- 逻辑层热重载(2026-11-29) ----------

LOGIC_PATH = os.path.join(BASE, "relay_logic.py")
SPAM_PATH = os.path.join(BASE, "spam_filter.py")

ctx = types.SimpleNamespace(
    user_client=user_client,
    bot_client=bot_client,
    state=state,
    topics=topics,
    blocked=blocked,
    quarantined=quarantined,
    relayed=relayed,
    fwd_map=fwd_map,
    sent_map=sent_map,
    titles=titles,
    STATE_PATH=STATE_PATH,
    GROUP_ID=GROUP_ID,
    BOT_ID=BOT_ID,
    IGNORE_IDS=IGNORE_IDS,
    dm_enabled=DM_ENABLED,
    siy_enabled=SIY_ENABLED,
    quarantine_title=QUARANTINE_TITLE,
    ad_threshold=AD_THRESHOLD,
    ad_block_threshold=AD_BLOCK_THRESHOLD,
    stranger_mode=STRANGER_MODE,
    verify_timeout=VERIFY_TIMEOUT,
    verify_keyword=VERIFY_KEYWORD,
    verified=verified,
    initiated=initiated,
    bot_token=BOT_TOKEN,
    bot_username=BOT_USERNAME,
    proxy_url=PROXY_URL,
    start_ts=time.time(),
    topic_lock=topic_lock,
    inbound_lock=inbound_lock,
    outbound_lock=outbound_lock,
    inbound_q=inbound_q,
    outbound_q=outbound_q,
    skip_bot_relay=skip_bot_relay,
    log=log,
    save_json=save_json,
    ME_ID=None,
    BOT_PEER=None,
    request_reload=None,
)

_logic_handlers = []


def _load_logic_module():
    """把 relay_logic.py 加载成全新模块对象;失败抛异常,旧逻辑不受影响。"""
    import spam_filter

    importlib.reload(spam_filter)
    spec = importlib.util.spec_from_file_location("relay_logic", LOGIC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def request_reload():
    """热重载逻辑层:先加载新模块,成功才换 handler;失败保留旧逻辑。"""
    global _logic_handlers
    try:
        module = _load_logic_module()
    except Exception as e:
        log(f"逻辑热重载失败(保留旧逻辑): {e!r}")
        return False, str(e)
    for client, cb in _logic_handlers:
        try:
            client.remove_event_handler(cb)
        except Exception:
            pass
    try:
        _logic_handlers = module.register(ctx)
    except Exception as e:
        log(f"逻辑注册失败: {e!r}")
        return False, str(e)
    log("逻辑层已热重载")
    return True, ""


ctx.request_reload = request_reload


async def _logic_watcher():
    """盯逻辑文件 mtime,变了就自动热重载。"""
    def mtimes():
        out = []
        for p in (LOGIC_PATH, SPAM_PATH):
            try:
                out.append(os.path.getmtime(p))
            except OSError:
                out.append(0)
        return tuple(out)

    last = mtimes()
    while True:
        await asyncio.sleep(5)
        cur = mtimes()
        if cur != last:
            last = cur
            await request_reload()


async def main():
    global BOT_PEER, ME_ID
    await user_client.start()
    asyncio.create_task(_keep_offline())
    me = await user_client.get_me()
    ME_ID = me.id
    log(f"已登录(userbot): {me.first_name} (id={me.id})")
    await bot_client.start(bot_token=BOT_TOKEN)
    bot_me = await bot_client.get_me()
    log(f"已登录(机器人): @{bot_me.username} (id={bot_me.id})")
    BOT_PEER = await user_client.get_input_entity(BOT_USERNAME)
    ctx.ME_ID = ME_ID
    ctx.BOT_PEER = BOT_PEER
    ok, info = await request_reload()
    if not ok:
        sys.exit(f"逻辑层加载失败: {info}")
    asyncio.create_task(_logic_watcher())
    log(f"话题群: {GROUP_ID},已映射陌生人: {len(topics)} 个")
    if TELETHON_PROXY:
        log(f"已走 {TELETHON_PROXY['proxy_type'].upper()} 代理")
    log("pm-relay 机器人版(单程序)运行中,逻辑层热重载开启")
    await asyncio.gather(
        user_client.run_until_disconnected(),
        bot_client.run_until_disconnected(),
    )


if __name__ == "__main__":
    asyncio.run(main())
