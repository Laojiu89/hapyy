"""relay3 逻辑层(可热重载,2026-11-29 拆分):转发/过滤/命令。

核心 relay3.py 负责连接与状态,通过 register(C) 注入上下文 C。
改本文件(或 spam_filter.py)后核心会自动重载,连接不断、不用重启。
手动重载:在任意话题发 /reload。
2026-12-09 合并上游新功能(见 CHANGES.md 第二十八节):陌生人人机验证(默认 report 不走)、
/lblock 本地屏蔽、/topics 话题列表、隔离复查/信息卡按钮、机器人命令菜单、归档修复。
注意:本次合并 relay3.py 加了新 ctx 字段,部署必须停服务重启,不能只热重载。
"""

import asyncio
import html
import json
import random
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from telethon import Button, events
from telethon.errors import FloodWaitError
from telethon.tl.functions.account import UpdateNotifySettingsRequest
from telethon.tl.functions.bots import SetBotCommandsRequest
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.functions.contacts import BlockRequest, GetBlockedRequest, SearchRequest, UnblockRequest
from telethon.tl.functions.folders import EditPeerFoldersRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.messages import (
    CreateForumTopicRequest,
    EditForumTopicRequest,
    ForwardMessagesRequest,
    GetForumTopicsRequest,
    SendReactionRequest,
)
from telethon.tl.types import (
    BotCommand,
    BotCommandScopeDefault,
    BotCommandScopePeer,
    InputFolderPeer,
    InputNotifyPeer,
    InputPeerNotifySettings,
    MessageActionTopicCreate,
    MessageMediaWebPage,
    PeerChannel,
    PeerUser,
    ReactionCustomEmoji,
    ReactionEmoji,
    UpdateMessageReactions,
    User,
)

from spam_filter import AD_THRESHOLD as DEFAULT_AD_THRESHOLD
from spam_filter import ad_score

C = None  # 核心注入的上下文(register 时赋值)


# ---------- 机器人命令菜单(2026-12-09,合并自上游):话题里输入 / 弹出命令列表,方便点选。
# 注意:没有举报命令(2026-12-02 已删共享黑名单,举报功能不存在),也不要列它。
BOT_COMMANDS = [
    ("dm", "主动私聊陌生人:/dm @用户名 [消息]"),
    ("block", "拉黑当前话题的对方"),
    ("unblock", "解除拉黑:/unblock [ID]"),
    ("blocklist", "查看拉黑名单"),
    ("unverify", "取消验证:当前话题的对方下次私聊需重新验证"),
    ("lblock", "本地屏蔽:只拦中继转发,不调官方拉黑"),
    ("lunblock", "取消本地屏蔽"),
    ("release", "放行被隔离的人:/release <ID>(隔离话题里用)"),
    ("reload", "热重载逻辑层"),
    ("topics", "列出所有话题和直达链接"),
]


async def _set_bot_commands():
    """把命令菜单推给 Bot API(每次注册都推一次,失败只记日志)。
    菜单只在输入 / 时提示,命令本身的实际分发在 on_bot_incoming。
    默认 scope 和话题群 scope 各推一次:2026-11-30 的老菜单只推过群 scope(仅 /dm),
    后来只推默认 scope 的更新盖不到群里,群里一直只显示 /dm(2026-12-09 查实)。
    两边都推,以后改菜单不会再出现群里还是旧菜单的情况。"""
    cmds = [BotCommand(command=name, description=desc) for name, desc in BOT_COMMANDS]
    try:
        await C.bot_client(
            SetBotCommandsRequest(
                scope=BotCommandScopeDefault(),
                lang_code="",
                commands=cmds,
            )
        )
        C.log("已更新机器人命令菜单")
    except Exception as e:
        C.log(f"设置命令菜单失败: {e!r}")
    try:
        peer = await C.bot_client.get_input_entity(C.GROUP_ID)
        await C.bot_client(
            SetBotCommandsRequest(
                scope=BotCommandScopePeer(peer=peer),
                lang_code="",
                commands=cmds,
            )
        )
        C.log("已更新话题群命令菜单")
    except Exception as e:
        C.log(f"设置话题群命令菜单失败: {e!r}")


def register(ctx):
    global C
    C = ctx
    # 编辑/删除/反应同步映射(2026-12-02 移植自上游):存在 state 里,热重载后还在。
    if not hasattr(C, "sync_map"):
        C.sync_map = C.state.setdefault("sync_map", {})
    if not hasattr(C, "sync_rev"):
        C.sync_rev = C.state.setdefault("sync_rev", {})
    # 人机验证相关(2026-12-09):verified/initiated 存在 state 里,老 state 自动补齐;
    # pending_verify 只放内存,服务重启后正在验证的人需重新触发验证。
    if not hasattr(C, "verified"):
        C.verified = C.state.setdefault("verified", {})
    if not hasattr(C, "initiated"):
        C.initiated = C.state.setdefault("initiated", {})
    if not hasattr(C, "pending_verify"):
        C.pending_verify = {}
    ctx.user_client.add_event_handler(on_user_incoming, events.NewMessage(incoming=True))
    ctx.user_client.add_event_handler(on_user_outgoing, events.NewMessage(outgoing=True))
    ctx.bot_client.add_event_handler(on_bot_incoming, events.NewMessage(incoming=True))
    ctx.bot_client.add_event_handler(on_bot_callback, events.CallbackQuery())
    # 消息编辑 / 删除同步(2026-12-01):入站(私聊)由 user_client 收。
    # 出站(话题)也由 user_client 收——机器人收不到别人删群消息的事件(实测 22:31 机器人没收到删除事件,
    # 号端却收到了别群的删除事件),所以话题里的改/删必须由号端监听。
    ctx.user_client.add_event_handler(on_user_incoming_edited, events.MessageEdited(incoming=True))
    ctx.user_client.add_event_handler(on_user_incoming_deleted, events.MessageDeleted())
    ctx.user_client.add_event_handler(on_user_outgoing_edited, events.MessageEdited())
    ctx.user_client.add_event_handler(on_user_outgoing_deleted, events.MessageDeleted())
    # 贴表情同步(2026-12-02 移植自上游):双击消息贴的表情在话题和私聊之间双向同步,
    # 只注册在 userbot 侧(userbot 同时在群和私聊里)。
    # Raw 事件本身就是原始 Update,types 限定只收 UpdateMessageReactions。
    ctx.user_client.add_event_handler(on_user_reaction, events.Raw(types=UpdateMessageReactions))
    # 验证超时巡检:热重载时先停旧任务再起新任务,避免重复跑。
    old_verify = getattr(ctx, "_verify_sweep_task", None)
    if old_verify is not None:
        old_verify.cancel()
    ctx._verify_sweep_task = asyncio.create_task(_verify_sweeper())
    asyncio.create_task(_set_bot_commands())
    # 启动时一次性任务(对账 + 归档巡检):热重载时不再重复跑。
    if not getattr(ctx, "_startup_done", False):
        ctx._startup_done = True
        asyncio.create_task(_startup_tasks())
    return [
        (ctx.user_client, on_user_incoming),
        (ctx.user_client, on_user_outgoing),
        (ctx.bot_client, on_bot_incoming),
        (ctx.bot_client, on_bot_callback),
        (ctx.user_client, on_user_incoming_edited),
        (ctx.user_client, on_user_incoming_deleted),
        (ctx.user_client, on_user_outgoing_edited),
        (ctx.user_client, on_user_outgoing_deleted),
        (ctx.user_client, on_user_reaction),
    ]


async def _startup_tasks():
    """启动时跑一次:话题对账(补映射、清理失效话题)+ 归档巡检。"""
    try:
        await reconcile_topics()
    except Exception as e:
        C.log(f"启动对账异常(忽略,不影响中继): {e!r}")
    try:
        await sweep_archives()
    except Exception as e:
        C.log(f"启动归档巡检异常(忽略,不影响中继): {e!r}")


def display_name(user):
    name = ((user.first_name or "") + " " + (user.last_name or "")).strip()
    return name or (user.username or str(user.id))


def _plain(t):
    if t is None:
        return ""
    if isinstance(t, str):
        return t
    if isinstance(t, dict):
        return _plain(t.get("text"))
    return _plain(getattr(t, "text", None))


def message_text(msg):
    text = getattr(msg, "text", None) or ""
    try:
        todo = getattr(getattr(msg, "media", None), "todo", None)
        if todo is not None:
            parts = [_plain(getattr(todo, "title", None))]
            items = getattr(todo, "items", None) or getattr(todo, "list", None)
            if items is None and hasattr(todo, "to_dict"):
                try:
                    d = todo.to_dict()
                    items = d.get("items") or d.get("list") or []
                except Exception:
                    items = []
            for it in items or []:
                parts.append(_plain(it.get("title") or it.get("text") if isinstance(it, dict) else getattr(it, "title", None) or getattr(it, "text", None)))
            todo_text = " ".join(p for p in parts if p)
            if todo_text:
                return (text + " " + todo_text).strip() if text else todo_text
    except Exception:
        pass
    return text


def _cap(d, limit=3000):
    if len(d) > limit:
        for k in list(d)[: len(d) - limit]:
            del d[k]


def is_replay(message):
    """重放的旧消息(早于启动前 30 分钟):重部署/重启后 session 追赶离线消息会重放,
    跳过它,防止旧私聊/旧回复被重复转发。"""
    date = getattr(message, "date", None)
    if date is None:
        return False
    try:
        return date.timestamp() < C.start_ts - 1800
    except Exception:
        return False


def remember_relayed(topic_id, msg_id):
    """记下本服务发进话题的消息 ID,防回环(自己的消息不再当成回复转发)。"""
    lst = C.relayed.setdefault(str(topic_id), [])
    lst.append(msg_id)
    if len(lst) > 1000:
        del lst[: len(lst) - 1000]
    C.save_json(C.STATE_PATH, C.state)


def resolve_anchor(quote_dm):
    """私聊被引用消息 ID -> 话题副本消息 ID。"""
    if not quote_dm:
        return None
    v = C.sent_map.get(str(quote_dm))
    if v:
        return int(v)
    for gid, dmid in C.fwd_map.items():
        if dmid == quote_dm:
            return int(gid)
    return None


def resolve_quote_dm(topic_msg_id):
    """话题被引用消息 ID -> 私聊原消息 ID。"""
    v = C.fwd_map.get(str(topic_msg_id))
    if v:
        return int(v)
    for dmid, gid in C.sent_map.items():
        if int(gid) == topic_msg_id:
            return int(dmid)
    return None


async def block_user(user_id):
    try:
        peer = await C.user_client.get_input_entity(user_id)
        await C.user_client(BlockRequest(id=peer))
        C.log(f"Telegram 已拉黑 user={user_id}")
    except Exception as e:
        C.log(f"Telegram 拉黑失败 user={user_id}: {e!r}")


async def unblock_user(user_id):
    try:
        peer = await C.user_client.get_input_entity(user_id)
        await C.user_client(UnblockRequest(id=peer))
        C.log(f"Telegram 已解除拉黑 user={user_id}")
    except Exception as e:
        C.log(f"Telegram 解除拉黑失败 user={user_id}: {e!r}")


def is_contact_user(user):
    return bool(getattr(user, "contact", False) or getattr(user, "mutual_contact", False))


async def _delete_later(client, msg_ids, delay):
    """延迟删除群消息(/dm 命令 1 秒、提示 10 秒,2026-11-29)。"""
    await asyncio.sleep(delay)
    try:
        await client.delete_messages(C.GROUP_ID, msg_ids)
    except Exception as e:
        C.log(f"自动删除失败 ids={msg_ids}: {e!r}")


# ---------- 自动归档(带限流) ----------
ARCHIVE_MIN_INTERVAL = 60  # 同一用户两次归档调用最短间隔(秒)
_archive_blocked_until = 0.0  # FloodWait 解禁时间戳(单调时间);在此之前跳过所有归档调用
_archive_last_ok = {}  # user_id -> 上次归档成功的时间戳(单调时间)
_archive_dirty = set()  # user_id:自上次归档后又有新活动(私聊/回复),下次归档不能跳过
_archive_resweep_scheduled = False  # 撞限流后是否已排了补扫任务
_sweep_running = False  # 归档巡检是否在跑(防重入)


def mark_archive_dirty(user_id):
    """记一笔:这个人自上次归档后又有新活动,下次归档必须重新调用,不能靠"最近归档过"跳过。
    由 on_user_incoming(非联系人新私聊)和 on_bot_incoming(回复发出后)调用。"""
    _archive_dirty.add(user_id)


def _schedule_archive_resweep():
    """撞限流解禁后自动补扫一次归档巡检(只排一个任务,重复调用不重复排)。"""
    global _archive_resweep_scheduled
    if _archive_resweep_scheduled:
        return
    _archive_resweep_scheduled = True
    asyncio.create_task(_archive_resweep_after_wait())


async def _archive_resweep_after_wait():
    """等到 FloodWait 解禁,再跑一次归档巡检,把限流期间漏归的补上。"""
    global _archive_resweep_scheduled
    try:
        wait = max(0, _archive_blocked_until - time.monotonic())
        if wait:
            await asyncio.sleep(wait)
        await sweep_archives()
    except Exception as e:
        C.log(f"归档补扫失败: {e!r}")
    finally:
        _archive_resweep_scheduled = False


async def maybe_archive(user, verbose=True):
    """非联系人私聊归档(移到归档文件夹 folder_id=1),返回是否确认已归档。
    联系人(含互为联系人)不归档。失败只记日志,不影响转发。
    节流:EditPeerFoldersRequest 限流很严,最近 60 秒内归档过且之后无新活动就跳过;
    有新活动(脏标记)时即使在 60 秒内也要重新调用,否则私聊会被顶回主列表;
    撞上 FloodWait 后记下解禁时间并排一次补扫,窗口内不再调用,不刷屏。
    注意:本函数不做"静音"(上游 maybe_archive 会在归档后把私聊静音,本地版不合该行为,
    陌生人私聊仍按手机系统设置响铃/推送)。"""
    global _archive_blocked_until
    if is_contact_user(user):
        return False
    now = time.monotonic()
    if now < _archive_blocked_until:
        return False
    last = _archive_last_ok.get(user.id)
    if last is not None and now - last < ARCHIVE_MIN_INTERVAL:
        if user.id not in _archive_dirty:
            return True  # 60 秒内已归档过且无新活动,视为已归档,不再调用
    try:
        peer = await C.user_client.get_input_entity(user)
    except FloodWaitError as e:
        _archive_blocked_until = time.monotonic() + e.seconds + 60
        C.log(f"自动归档被限流, {e.seconds} 秒后恢复(期间跳过归档,不再刷日志): {e!r}")
        _schedule_archive_resweep()
        return False
    except Exception as e:
        C.log(f"自动归档失败 user={user.id}: {e!r}")
        return False
    try:
        await C.user_client(
            EditPeerFoldersRequest(folder_peers=[InputFolderPeer(peer=peer, folder_id=1)])
        )
        _archive_last_ok[user.id] = now
        _archive_dirty.discard(user.id)
        if verbose:
            C.log(f"已自动归档非联系人私聊 user={user.id}")
        return True
    except FloodWaitError as e:
        _archive_blocked_until = time.monotonic() + e.seconds + 60
        C.log(f"自动归档被限流, {e.seconds} 秒后恢复(期间跳过归档,不再刷日志): {e!r}")
        _schedule_archive_resweep()
        return False
    except Exception as e:
        C.log(f"自动归档失败 user={user.id}: {e!r}")
        return False


async def _dialog_folder_map():
    """取全部私聊的文件夹状态:user_id -> folder_id(0 主列表,1 归档,None=没找到)。
    取不到(限流/异常)返回 None,调用方按"不知道"处理,不做任何清理判断。"""
    try:
        folders = {}
        async for d in C.user_client.iter_dialogs():
            ent = getattr(d, "entity", None)
            if isinstance(ent, User):
                folders[ent.id] = getattr(d, "folder", 0) or 0
        return folders
    except Exception as e:
        C.log(f"取私聊文件夹状态失败: {e!r}")
        return None


async def sweep_archives():
    """启动巡检:把已有话题的陌生人私聊逐个确认归档状态。
    服务重启期间被顶回主列表的私聊,靠这一遍补齐,不必等对方下条消息。
    先批量取文件夹状态:只处理主列表里的,已在归档文件夹里的直接计数、不重复调用;
    每归档成功一个睡 3 秒,避免 EditPeerFoldersRequest 连续调用撞 FloodWait。
    巡检本身加防重入锁,启动任务和限流补扫同时触发时只跑一个。"""
    global _sweep_running
    if _sweep_running:
        C.log("归档巡检跳过:已有巡检在跑")
        return
    _sweep_running = True
    try:
        folders = await _dialog_folder_map()
        n = 0
        for key in list(C.topics.keys()):
            uid = int(key)
            if folders is not None:
                if uid not in folders:
                    continue  # 不在私聊列表里(已删对话/被拉黑),不处理
                if folders[uid] == 1:
                    n += 1
                    continue  # 已在归档文件夹,计数,不重复调用
            try:
                entity = await C.user_client.get_entity(uid)
            except Exception:
                continue
            if entity is not None and await maybe_archive(entity, verbose=False):
                n += 1
                await asyncio.sleep(3)
        C.log(f"启动归档巡检完成: 已确认归档 {n} 个陌生人私聊")
    finally:
        _sweep_running = False


async def _topic_alive(topic_id):
    try:
        msg = await C.bot_client.get_messages(C.GROUP_ID, ids=topic_id)
        return msg is not None
    except Exception as e:
        # 话题已被删时报 TOPIC_ID_INVALID / MSG_ID_INVALID,按失效处理;
        # 其他异常(网络抖动)按还在处理,避免误删映射
        if "TOPIC_ID_INVALID" in str(e) or "MSG_ID_INVALID" in str(e):
            return False
        return True


async def reconcile_topics():
    """启动对账:按群里话题标题的 ' | <user_id>' 后缀重建映射。
    补齐新话题;只清理经确认已失效的话题映射(逐个验活),避免误删
    朋友版旧话题(标题里没有 ID 后缀,无法从标题反推)。
    只有完整取完话题列表才做清理,取不到或取一半时只补齐、不清理。"""
    try:
        found = {}
        offset_date = None
        offset_id = 0
        offset_topic = 0
        complete = False
        while True:
            res = await C.user_client(GetForumTopicsRequest(
                peer=C.GROUP_ID, offset_date=offset_date,
                offset_id=offset_id, offset_topic=offset_topic, limit=100))
            batch = getattr(res, "topics", []) or []
            if not batch:
                complete = True
                break
            for t in batch:
                m = re.search(r"\|\s*(\d+)\s*$", getattr(t, "title", "") or "")
                if m:
                    uid = m.group(1)
                    if uid not in found or t.id > found[uid]:
                        found[uid] = t.id
            if len(batch) < 100:
                complete = True
                break
            last = batch[-1]
            offset_date = getattr(last, "date", None)
            offset_id = getattr(last, "id", 0)
            offset_topic = getattr(last, "id", 0)
        added = 0
        for uid, tid in found.items():
            if C.topics.get(uid) != tid:
                C.topics[uid] = tid
                added += 1
        removed = 0
        if complete and found:
            for uid in list(C.topics):
                if uid not in found:
                    # 标题里没 ID 后缀的旧话题无法反推,逐个验活,确认没了才删映射。
                    if not await _topic_alive(C.topics[uid]):
                        del C.topics[uid]
                        removed += 1
        if added or removed:
            C.save_json(C.STATE_PATH, C.state)
        C.log(f"话题对账完成: 群内 {len(found)} 个用户话题,补齐 {added} 个"
              f",清理失效 {removed} 个")
    except Exception as e:
        C.log(f"话题对账失败(用现有映射继续): {e!r}")


# ---------- 话题 ----------
def _quarantine_title():
    """隔离复查话题名(默认 '🗑 垃圾消息'),relay.json 可配 quarantine_topic_title。"""
    return getattr(C, "quarantine_title", "🗑 垃圾消息") or "🗑 垃圾消息"


def _ad_threshold():
    return getattr(C, "ad_threshold", DEFAULT_AD_THRESHOLD) or DEFAULT_AD_THRESHOLD


def _ad_block_threshold():
    """高分自动拉黑阈值(折中档):>= 此分走现行自动拉黑,低于此分且 >= ad_threshold 进隔离。"""
    return getattr(C, "ad_block_threshold", 6) or 6


async def _create_forum_topic(title):
    result = await C.bot_client(
        CreateForumTopicRequest(peer=C.GROUP_ID, title=title, icon_color=0x6FB9F0)
    )
    updates = getattr(result, "updates", [])
    if not isinstance(updates, list):
        updates = getattr(updates, "updates", [])
    for upd in updates:
        msg = getattr(upd, "message", None)
        if msg is not None and isinstance(
            getattr(msg, "action", None), MessageActionTopicCreate
        ):
            return msg.id
    raise RuntimeError("创建话题失败:未在返回中找到话题消息")


async def ensure_spam_topic():
    """隔离复查话题(垃圾话题):标题可配(默认 '🗑 垃圾消息');已有缓存的映射先验活。
    折中档:高分消息按现行行为自动拉黑后也转到这里,中分消息进这里等复查。"""
    async with C.topic_lock:
        topic_id = C.state.get("spam_topic")
        if topic_id:
            if await _topic_alive(topic_id):
                return topic_id
            C.log(f"垃圾话题已失效 topic={topic_id},重建")
        topic_id = await _create_forum_topic(_quarantine_title())
        C.state["spam_topic"] = topic_id
        C.save_json(C.STATE_PATH, C.state)
        header = (
            f"{_quarantine_title()}\n"
            "疑似广告的私聊会被转到这里,不单独建话题。\n"
            "高分:已自动拉入 Telegram 官方黑名单;中分:等你复查。\n"
            "确认是广告:发 /block <ID> 拉黑;\n"
            "误杀:发 /release <ID> 放行,对方的消息会恢复正常中继。"
        )
        await C.bot_client.send_message(C.GROUP_ID, header, reply_to=topic_id)
        C.log(f"新建垃圾话题 topic={topic_id}")
        return topic_id


async def ensure_topic(user):
    """返回 (topic_id, 是否新建)。映射的话题每次都验活,删过话题下次消息就重建。
    新话题标题带 ' | <id>' 后缀,供启动对账反推。"""
    key = str(user.id)
    async with C.topic_lock:
        if key in C.topics:
            topic_id = C.topics[key]
            if await _topic_alive(topic_id):
                return topic_id, False
            C.log(f"话题已失效 user={user.id} topic={topic_id},删掉映射重建话题")
            del C.topics[key]
            C.save_json(C.STATE_PATH, C.state)
        try:
            fresh = await C.user_client.get_entity(user.id)
            if fresh is not None:
                user = fresh
        except Exception as e:
            C.log(f"刷新用户信息失败 user={user.id}: {e!r}")
        # 标题带 ID 后缀:群里按标题能找到对应用户,服务重启后对账也能重建映射。
        title = (display_name(user) or "").strip()
        if not title and getattr(user, "username", None):
            title = f"@{user.username}"
        title = f"{title or '新消息'} | {user.id}"[:128]
        topic_id = await _create_forum_topic(title)
        C.topics[key] = topic_id
        C.titles[key] = title
        C.save_json(C.STATE_PATH, C.state)
        uname = f"@{user.username}" if user.username else "(无用户名)"
        header = (
            f"👤 {display_name(user)}\n"
            f"用户名:{uname}\n"
            f"ID:{user.id}\n"
            f"—— 直接在这个话题里打字/发图回复,就会以本号名义发给对方 ——\n"
            f"拉黑此人:发 /block(解除 /unblock,看名单 /blocklist),或点下面的按钮"
        )
        sent = await C.bot_client.send_message(
            C.GROUP_ID, header, reply_to=topic_id,
            buttons=[[Button.inline("🚫 拉黑", f"t:block:{user.id}".encode())]],
        )
        remember_relayed(topic_id, sent.id)
        C.log(f"新建话题 user={user.id} topic={topic_id}")
        await maybe_archive(user)
        return topic_id, True


def _bot_api_delete_forum_topic_sync(token, proxy_url, chat_id, topic_id):
    """同步调用 Bot API deleteForumTopic(供 asyncio.to_thread 调用)。
    Telethon 1.45/1.46 均无 DeleteForumTopicRequest,只能走 Bot API。
    proxy_url 为 None 时直连,否则经 relay.json 里那个 HTTP 代理。
    返回 None 表示成功,失败返回 Telegram 的真实错误描述(调用方如实提示用户)。"""
    url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
    payload = json.dumps(
        {"chat_id": chat_id, "message_thread_id": topic_id}
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    if proxy_url:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8"))
        except Exception:
            return f"HTTP {e.code}"
        return str(body.get("description") or body)
    except Exception as e:
        return str(e)
    if not body.get("ok"):
        return str(body.get("description") or body)
    return None


async def delete_user_topic(user_id):
    """删除某人的个人话题(拉黑时自动清理),并清掉 topics/titles 映射。
    返回 (是否删掉了话题, 失败原因):失败原因 None 表示成功或无需删除(没话题/是垃圾话题);
    有失败原因时调用方要如实告诉用户(比如机器人没开「管理话题」权限),别让用户以为话题已删。"""
    key = str(user_id)
    topic_id = C.topics.get(key)
    if not topic_id:
        return False, None
    if topic_id == C.state.get("spam_topic"):
        return False, None
    token = getattr(C, "bot_token", None)
    if not token:
        err = "未配置 bot_token(需 relay3.py 传入)"
        C.log(f"删除话题失败 user={user_id}: {err}")
        return False, err
    err = await asyncio.to_thread(
        _bot_api_delete_forum_topic_sync,
        token, getattr(C, "proxy_url", None), C.GROUP_ID, topic_id,
    )
    if err is not None:
        C.log(f"删除话题失败 user={user_id} topic={topic_id}: {err}")
        return False, err
    C.topics.pop(key, None)
    C.titles.pop(key, None)
    C.save_json(C.STATE_PATH, C.state)
    C.log(f"已删除话题 user={user_id} topic={topic_id}")
    return True, None


def _delete_topic_hint():
    """删话题失败时的提示:机器人缺「管理话题」权限是最常见原因。"""
    bot_name = (getattr(C, "bot_username", "") or "").strip()
    who = f"@{bot_name}" if bot_name else "机器人"
    return f"请在群设置里给 {who} 开「管理话题」权限，之后再拉黑会自动删话题。"


async def _delete_topic_later(user_id, delay=3):
    """手动 /block 后等 3 秒再删话题,让确认消息能被看到;3 秒内又解封就跳过。
    删失败时在 General 补一条真实原因,别让用户以为话题已删。"""
    await asyncio.sleep(delay)
    if str(user_id) in C.blocked:
        _deleted, err = await delete_user_topic(user_id)
        if err is not None:
            try:
                await C.bot_client.send_message(
                    C.GROUP_ID,
                    f"⚠️ 话题未能自动删除（删话题失败：{err}）。{_delete_topic_hint()}",
                )
            except Exception:
                pass


async def maybe_rename_topic(user, topic_id):
    """对方改名后同步话题标题(保留 ' | <id>' 后缀)。失败也记录标题,避免每条消息重试。"""
    key = str(user.id)
    want_name = (display_name(user) or "").strip()
    if not want_name and getattr(user, "username", None):
        want_name = f"@{user.username}"
    new_title = f"{want_name or '新消息'} | {user.id}"[:128]
    if not new_title or C.titles.get(key) == new_title:
        return
    try:
        await C.bot_client(
            EditForumTopicRequest(peer=C.GROUP_ID, topic_id=topic_id, title=new_title)
        )
        C.log(f"话题改名同步 user={user.id} topic={topic_id} -> {new_title!r}")
    except Exception as e:
        C.log(f"话题改名失败 user={user.id} topic={topic_id}: {e!r}")
    C.titles[key] = new_title
    C.save_json(C.STATE_PATH, C.state)


async def _forward_spam(sender, message_id, topic_id):
    await C.user_client(
        ForwardMessagesRequest(
            from_peer=sender.id,
            id=[message_id],
            to_peer=C.GROUP_ID,
            top_msg_id=topic_id,
            random_id=[random.getrandbits(63)],
        )
    )


async def quarantine_message(sender, message, score, reasons):
    """把疑似广告进隔离复查话题,并记入 state['quarantined'],附 /block /release。
    失败(比如话题创建失败)时返回 False,调用方应把消息按正常流程转发。"""
    key = str(sender.id)
    q = C.quarantined.get(key) or {"name": display_name(sender), "at": time.strftime("%Y-%m-%d %H:%M"), "count": 0}
    q["count"] += 1
    q["reasons"] = reasons
    q["sample"] = (getattr(message, "text", None) or "")[:200]
    C.quarantined[key] = q
    C.save_json(C.STATE_PATH, C.state)
    try:
        topic_id = await ensure_spam_topic()
    except Exception as e:
        C.log(f"隔离复查失败(垃圾话题不可用) user={sender.id}: {e!r}")
        return False
    uname = f"@{sender.username}" if getattr(sender, "username", None) else "无"
    header = (
        f"🚫 疑似广告(评分 {score})\n"
        f"👤 {display_name(sender)} {uname} (ID {sender.id})\n"
        f"原因:{'、'.join(reasons)}\n"
        f"点下面的按钮处理(命令也还能用:/block {sender.id} 拉黑 "
        f"/release {sender.id} 放行)"
    )
    try:
        sent = await C.bot_client.send_message(
            C.GROUP_ID, header, reply_to=topic_id,
            buttons=[[
                Button.inline("🚫 拉黑", f"q:block:{sender.id}".encode()),
                Button.inline("✅ 放行", f"q:release:{sender.id}".encode()),
            ]],
        )
        remember_relayed(topic_id, sent.id)
        await _forward_spam(sender, message.id, topic_id)
        C.log(f"疑似广告进隔离复查 user={sender.id} score={score} reasons={reasons}")
        await maybe_archive(sender, verbose=False)
        return True
    except Exception as e:
        C.log(f"隔离复查失败 user={sender.id}: {e!r}")
        return False


# ---------- 陌生人私聊 -> 话题(机器人发) ----------

async def _rebuild_topic_for_thread(topic_id):
    """话题在发送中途被删了:按旧 topic_id 找到对应的人,清掉映射重建话题,返回新 topic_id。
    找不到人/重建失败返回 None,调用方按原错误处理。"""
    key = None
    for k, tid in list(C.topics.items()):
        if int(tid) == int(topic_id):
            key = k
            break
    if key is None:
        return None
    C.topics.pop(key, None)
    C.save_json(C.STATE_PATH, C.state)
    try:
        user = await C.user_client.get_entity(int(key))
    except Exception as e:
        C.log(f"话题重建失败(找不到用户) user={key}: {e!r}")
        return None
    if user is None:
        return None
    try:
        new_tid, _ = await ensure_topic(user)
        C.log(f"话题已被删除,已重建 user={key} topic={topic_id} -> {new_tid}")
        return new_tid
    except Exception as e:
        C.log(f"话题重建失败 user={key}: {e!r}")
        return None


async def _post_inbound_once(sender, msg, topic_id, reply_to_override=None):
    rt = getattr(msg, "reply_to", None)
    quote_dm = getattr(rt, "reply_to_msg_id", None) if rt else None
    anchor = resolve_anchor(quote_dm)
    reply_to = reply_to_override if reply_to_override is not None else (anchor or topic_id)
    media = getattr(msg, "media", None)
    if isinstance(media, MessageMediaWebPage):
        media = None
    is_todo = media is not None and getattr(media, "todo", None) is not None
    sent = None
    if media is None or is_todo:
        text = message_text(msg) if is_todo else (msg.text or "")
        entities = None if is_todo else (msg.entities or None)
        try:
            sent = await C.bot_client.send_message(
                C.GROUP_ID, text, reply_to=reply_to, formatting_entities=entities
            )
        except Exception:
            sent = await C.bot_client.send_message(C.GROUP_ID, text, reply_to=reply_to)
    elif getattr(media, "poll", None) is not None or getattr(media, "dice", None) is not None \
            or getattr(media, "contact", None) is not None or getattr(media, "geo", None) is not None \
            or getattr(media, "venue", None) is not None:
        # 投票/骰子/联系人/位置等小众类型:机器人重发不了,userbot 直接原生转发(无引用框)
        result = await C.user_client(
            ForwardMessagesRequest(
                from_peer=sender.id,
                id=[msg.id],
                to_peer=C.GROUP_ID,
                top_msg_id=topic_id,
                random_id=[random.getrandbits(63)],
            )
        )
        updates = getattr(result, "updates", [])
        if not isinstance(updates, list):
            updates = getattr(updates, "updates", [])
        for upd in updates:
            m = getattr(upd, "message", None)
            if m is not None and getattr(m, "id", None):
                sent = m
                C.skip_bot_relay.add(m.id)
    else:
        # 常规媒体:转发给机器人私聊中转(静默,已归档,不打扰)-> 机器人重发进话题 -> 删中转消息
        # (2026-12-10 删中转群选项:relay.json 不配 handoff_group_id,永远走机器人私聊中转)
        handoff_peer = C.BOT_PEER
        async with C.inbound_lock:
            await C.user_client(
                ForwardMessagesRequest(
                    from_peer=sender.id,
                    id=[msg.id],
                    to_peer=handoff_peer,
                    random_id=[random.getrandbits(63)],
                    silent=True,
                )
            )
            bot_msg = await asyncio.wait_for(C.inbound_q.get(), timeout=30)
            try:
                sent = await C.bot_client.send_file(
                    C.GROUP_ID,
                    bot_msg.media,
                    caption=bot_msg.text or None,
                    formatting_entities=bot_msg.entities or None,
                    reply_to=reply_to,
                )
            except Exception:
                sent = await C.bot_client.send_file(
                    C.GROUP_ID, bot_msg.media, caption=bot_msg.text or None, reply_to=reply_to
                )
            try:
                await C.user_client.delete_messages(handoff_peer, [bot_msg.id])
            except Exception:
                pass
    if sent is not None and getattr(sent, "id", None):
        C.fwd_map[str(sent.id)] = msg.id
        _cap(C.fwd_map)
        # 记同步映射(2026-12-02 移植自上游):对方私聊原消息 <-> 话题里的副本,编辑/删除/已读/反应同步靠它
        _remember_sync_pair(sent.id, sender.id, msg.id, "in")
        # 对方消息已进话题,标为已读:对方那边勾变双勾(2026-12-02 移植自上游)
        await _mark_dm_read(sender.id, msg.id)
        C.save_json(C.STATE_PATH, C.state)
    C.log(f"已发话题 user={sender.id} topic={topic_id} msg={msg.id}")


async def post_inbound(sender, msg, topic_id):
    """入站转发(带话题删后重建重试):正常发一次;只有撞上"话题不存在"
    (MESSAGE_THREAD_NOT_FOUND)时才重建话题再发一次,其他错误直接抛给调用方。
    旧话题里的引用锚点在新话题里无效,重试时 reply_to 强制指向新话题。
    所有调用方(入站、补查、验证通过后转发)都走这个包装,都能受益。"""
    try:
        await _post_inbound_once(sender, msg, topic_id)
    except Exception as e:
        err = repr(e).lower().replace("_", " ")
        if "thread not found" not in err:
            raise
        new_tid = await _rebuild_topic_for_thread(topic_id)
        if new_tid is None:
            raise
        await _post_inbound_once(sender, msg, new_tid, reply_to_override=new_tid)


# ---------- 话题回复 -> 对方(userbot 发) ----------

async def send_outbound(msg, user_id, topic_id):
    quote_dm = resolve_quote_dm(msg.reply_to_msg_id) if msg.reply_to_msg_id else None
    media = getattr(msg, "media", None)
    if isinstance(media, MessageMediaWebPage):
        media = None
    sent_dm = None
    if media is None:
        text = msg.text or ""
        if not text:
            return
        try:
            sent_dm = await C.user_client.send_message(
                user_id, text, formatting_entities=msg.entities or None, reply_to=quote_dm
            )
        except Exception:
            sent_dm = await C.user_client.send_message(user_id, text)
    else:
        # 媒体:userbot 直接从话题取原图重发给对方,不经机器人私聊中转(2026-11-26);
        # 取不到时回退旧中转(机器人转发给你的账号 -> userbot 重发 -> 删中转消息)
        async with C.outbound_lock:
            src = None
            try:
                src = await C.user_client.get_messages(C.GROUP_ID, ids=msg.id)
            except Exception:
                src = None
            if src is not None and getattr(src, "media", None):
                try:
                    sent_dm = await C.user_client.send_file(
                        user_id,
                        src.media,
                        caption=src.text or None,
                        formatting_entities=src.entities or None,
                        reply_to=quote_dm,
                    )
                except Exception:
                    sent_dm = await C.user_client.send_file(
                        user_id, src.media, caption=src.text or None
                    )
            else:
                await C.bot_client(
                    ForwardMessagesRequest(
                        from_peer=C.GROUP_ID,
                        id=[msg.id],
                        to_peer=C.ME_ID,
                        random_id=[random.getrandbits(63)],
                        silent=True,
                    )
                )
                my_msg = await asyncio.wait_for(C.outbound_q.get(), timeout=30)
                try:
                    sent_dm = await C.user_client.send_file(
                        user_id,
                        my_msg.media,
                        caption=my_msg.text or None,
                        formatting_entities=my_msg.entities or None,
                        reply_to=quote_dm,
                    )
                except Exception:
                    sent_dm = await C.user_client.send_file(
                        user_id, my_msg.media, caption=my_msg.text or None
                    )
                try:
                    await C.user_client.delete_messages(C.BOT_PEER, [my_msg.id])
                except Exception:
                    pass
    if sent_dm is not None and getattr(sent_dm, "id", None):
        C.sent_map[str(sent_dm.id)] = msg.id
        _cap(C.sent_map)
        # 记同步映射(2026-12-02 移植自上游):话题里这条消息 <-> 对方私聊里的这条,编辑/删除/已读/反应同步靠它
        _remember_sync_pair(msg.id, user_id, sent_dm.id, "out")
        C.save_json(C.STATE_PATH, C.state)
    C.log(f"回复已发出 topic={topic_id} -> user={user_id}")


async def handle_dm_command(msg, text, from_topic_id):
    """/dm @用户名 [消息]:主动私聊陌生人(2026-11-29)。建话题+以本号发首条,回复自动进话题。"""
    async def note(t, tid=None):
        target = tid or from_topic_id
        if target and int(target) != 1:
            sent_note = await C.bot_client.send_message(C.GROUP_ID, t, reply_to=target)
        else:
            sent_note = await C.bot_client.send_message(C.GROUP_ID, t)
        asyncio.create_task(_delete_later(C.bot_client, [sent_note.id], 10))

    _head, _, rest = text.partition(" ")
    rest = rest.strip()
    if not rest:
        # 没给用户名:等用户下一步直接发用户名,不用再拼在指令后面(2026-11-30)
        _old = C.state.pop("pending_dm_msg", None)
        if _old:
            try:
                await C.bot_client.delete_messages(C.GROUP_ID, [_old])
            except Exception:
                pass
        C.state["pending_dm"] = True
        prompt = await C.bot_client.send_message(
            C.GROUP_ID,
            "你要主动找谁？直接把对方的用户名发给我就行,比如 @xxx,我来帮你建话题。\n也可以一次发完:/dm @用户名 你想说的话",
        )
        C.state["pending_dm_msg"] = prompt.id
        C.save_json(C.STATE_PATH, C.state)
        return
    parts = rest.split(None, 1)
    target = parts[0]
    body = parts[1].strip() if len(parts) > 1 else ""
    try:
        if target.lstrip("@").isdigit():
            entity = await C.user_client.get_entity(int(target.lstrip("@")))
        else:
            entity = await C.user_client.get_entity(target)
    except Exception as e:
        await note(f"⚠️ 找不到这个人:{target}({e})")
        return
    if entity is None or getattr(entity, "bot", False):
        await note("⚠️ 对方是机器人或无法识别,没法私聊")
        return
    if entity.id == C.ME_ID:
        await note("⚠️ 不能给自己发")
        return
    if str(entity.id) in C.blocked:
        await note(f"⚠️ {display_name(entity)} 在拉黑名单里,先 /unblock {entity.id} 再发")
        return
    C.state.pop("pending_dm", None)
    C.save_json(C.STATE_PATH, C.state)
    try:
        topic_id, is_new_topic = await ensure_topic(entity)
    except Exception as e:
        await note(f"⚠️ 建话题失败:{e}")
        return
    if not body:
        if is_new_topic:
            await note(f"✅ 已建好 {display_name(entity)} 的话题,去里面打字就能聊了")
        else:
            await note(f"ℹ️ {display_name(entity)} 已有话题了,直接去里面打字就行")
        C.log(f"主动私聊(只建话题) user={entity.id} topic={topic_id} new={is_new_topic}")
        return
    try:
        sent = await C.user_client.send_message(entity.id, body)
    except Exception as e:
        await note(f"⚠️ 发送失败:{e}")
        return
    try:
        copy_msg = await C.bot_client.send_message(C.GROUP_ID, f"📤 我:{body}", reply_to=topic_id)
        if getattr(sent, "id", None):
            C.sent_map[str(sent.id)] = copy_msg.id
            _cap(C.sent_map)
            C.save_json(C.STATE_PATH, C.state)
    except Exception:
        pass
    C.log(f"主动私聊 user={entity.id} topic={topic_id} msg={getattr(sent, 'id', '?')}")
    await note(f"✅ 已发给 {display_name(entity)},去他的话题里继续聊")



# ---------- siy 主动开话题私聊 ----------
# 用户在中继群任一话题里发 "siy 对方名字",按名字找到对方并开新话题,
# 触发条件严格锚定:整条消息去首尾空白后必须以 siy + 空白开头,
# siy 前面不能有任何字母/数字/符号,中间也不能少空格(如 siy张三 不触发)。
# 这样普通回复里偶然出现 "siy 名字" 也不会误触发,除非整条消息就是指令。
SIY_CMD_RE = re.compile(r"^siy\s+(.+)$", re.IGNORECASE | re.DOTALL)

LINK_DELETE_DELAY = 1  # 回复 siy 后群里的话题链接消息停留秒数,到点自动删
SIY_CONFIRM_DELETE_DELAY = 1  # siy 确认消息（“已开新话题/已在旧话题继续”+ 入口链接）停留秒数,到点自动删


def _name_matches(user, query):
    q = query.lower()
    parts = [getattr(user, "first_name", "") or "",
             getattr(user, "last_name", "") or "",
             getattr(user, "username", "") or ""]
    return any(q in (p or "").lower() for p in parts if p)


async def resolve_siy_target(query):
    """解析 siy 后面的名字,返回 (user, candidates)。
    user 不为 None 时是唯一匹配;candidates 是多候选时的列表。"""
    query = (query or "").strip()
    if not query:
        return None, []
    # 1) 纯数字 ID
    if query.isdigit():
        try:
            return await C.user_client.get_entity(int(query)), []
        except Exception:
            return None, []
    # 2) @用户名 / 裸用户名
    uname = query[1:] if query.startswith("@") else query
    if re.fullmatch(r"[A-Za-z0-9_]{5,32}", uname):
        try:
            return await C.user_client.get_entity(uname), []
        except Exception:
            pass
    # 3) 显示名:先搜本地会话(最近 500 个),再走 Telegram 全局搜索
    candidates = []
    seen = set()
    try:
        async for dlg in C.user_client.iter_dialogs(limit=500):
            if not getattr(dlg, "is_user", False):
                continue
            u = dlg.entity
            if u is None or getattr(u, "id", None) in seen:
                continue
            if _name_matches(u, query):
                seen.add(u.id)
                candidates.append(u)
    except Exception as e:
        C.log(f"siy 本地搜索失败: {e!r}")
    if not candidates:
        try:
            res = await C.user_client(SearchRequest(q=query, limit=10))
            for u in getattr(res, "users", []) or []:
                if getattr(u, "id", None) not in seen:
                    seen.add(u.id)
                    candidates.append(u)
        except Exception as e:
            C.log(f"siy 全局搜索失败: {e!r}")
    if len(candidates) == 1:
        return candidates[0], []
    return None, candidates


def _topic_link(tid):
    """话题直达链接,点开直接进该话题。"""
    group_num = str(abs(C.GROUP_ID))
    if group_num.startswith("100"):
        group_num = group_num[3:]
    return f"https://t.me/c/{group_num}/{tid}"


async def _auto_delete_link(chat_id, msg_id, delay=LINK_DELETE_DELAY):
    """话题链接消息到点自动删。点链接的动作检测不到,所以用定时删;
    2 秒内没点上就重新回复 siy,或直接用话题里确认消息中的链接。"""
    await asyncio.sleep(delay)
    try:
        await C.user_client.delete_messages(chat_id, msg_id)
    except Exception as e:
        C.log(f"自动删除话题链接失败: {e!r}")


async def _topic_note(text, topic_id):
    """往话题里发一条提示(机器人身份);General 话题(topic 1)不带 reply_to。"""
    if topic_id and int(topic_id) != 1:
        sent = await C.bot_client.send_message(C.GROUP_ID, text, reply_to=int(topic_id))
    else:
        sent = await C.bot_client.send_message(C.GROUP_ID, text)
    remember_relayed(int(topic_id) if topic_id else 0, sent.id)
    return sent


# ---------- siy 信息卡:每次 siy 成功后,在话题里发一张对方的信息卡 ----------
# 注册时间插值点(与上游 .id 插件同一组数字、同一公式,两边算出来的注册年月一致)。
_ID_REG_POINTS = [
    (0, 1376438400),
    (5e7, 14e8),
    (15e7, 1451606400),
    (35e7, 1483228800),
    (5e8, 1514764800),
    (9e8, 1559347200),
    (11e8, 1585699200),
    (145e7, 1609459200),
    (215e7, 1640995200),
    (51e8, 1654041600),
    (56e8, 1672531200),
    (68e8, 1704067200),
    (78e8, 1735689600),
    (85e8, 1767225600),
]


def _id_registration(uid):
    """注册时间(基于用户 ID 估算,年月)。找不到对应区间时用首尾两点插值。"""
    if uid < 0:
        return "频道/群组"
    lower = _ID_REG_POINTS[0]
    upper = _ID_REG_POINTS[-1]
    for i in range(len(_ID_REG_POINTS) - 1):
        if _ID_REG_POINTS[i][0] <= uid <= _ID_REG_POINTS[i + 1][0]:
            lower, upper = _ID_REG_POINTS[i], _ID_REG_POINTS[i + 1]
            break
    try:
        ts = lower[1] + (uid - lower[0]) * (upper[1] - lower[1]) / (upper[0] - lower[0])
        d = datetime.fromtimestamp(ts)
        return f"{d.year}年{d.month}月"
    except Exception:
        return "未知"


async def fetch_id_info(user, chat_id):
    """查一个用户的信息卡,返回 HTML 文本;查不到返回 None(调用方只开话题、不发卡)。
    user 是已解析的 User 实体;chat_id 是触发所在的群,用于取入群时间(取不到省略)。
    内容:名字、用户名、ID、注册时间(ID 估算)、入群时间、DC、共同群、状态徽标（不含简介，2026-12-09 用户要求去掉）。"""
    uid = user.id
    try:
        user = await C.user_client.get_entity(uid)
        full = await C.user_client(GetFullUserRequest(user))
    except Exception as e:
        C.log(f"siy 查用户信息失败 user={uid}: {e!r}")
        return None
    full_user = getattr(full, "full_user", None)
    common = getattr(full_user, "common_chats_count", 0) or 0
    dc = "未知"
    try:
        fu = (getattr(full, "users", None) or [None])[0]
        photo = getattr(fu, "photo", None)
        if photo is None or photo.__class__.__name__ == "UserProfilePhotoEmpty":
            dc = "无头像"
        elif hasattr(photo, "dc_id"):
            dc = f"DC{photo.dc_id}"
    except Exception:
        pass
    joined = None
    try:
        chat = await C.user_client.get_entity(chat_id)
        part = await C.user_client(GetParticipantRequest(chat, user))
        date = getattr(getattr(part, "participant", None), "date", None)
        if date:
            if getattr(date, "tzinfo", None) is None:
                date = date.replace(tzinfo=timezone.utc)
            joined = date.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    first = getattr(user, "first_name", None) or ""
    last = getattr(user, "last_name", None) or ""
    username = getattr(user, "username", None)
    name = (first + (" " + last if last else "")).strip() \
        or (("@" + username) if username else f"用户 {uid}")
    status = [s for s in [
        getattr(user, "bot", False) and "🤖 机器人",
        getattr(user, "verified", False) and "✅ 已验证",
        getattr(user, "premium", False) and "⭐ Premium",
        getattr(user, "scam", False) and "⚠️ 诈骗",
        getattr(user, "fake", False) and "❌ 虚假",
    ] if s]
    esc = html.escape
    lines = [
        f"👤 <b>{esc(name)}</b>",
        "",
        "<b>基本信息：</b>",
        f"• 用户名：<code>{esc('@' + username if username else '无用户名')}</code>",
        f"• 用户ID：<code>{uid}</code>",
        f"• 注册时间（基于ID估算）：<code>{esc(_id_registration(uid))}</code>",
    ]
    if joined:
        lines.append(f"• 入群时间：<code>{esc(joined)}</code>")
    lines.append(f"• DC：<code>{esc(dc)}</code>")
    lines.append(f"• 共同群：<code>{common}</code> 个")
    if status:
        lines.append(f"• 状态：{' '.join(status)}")
    return "\n".join(lines)


async def _send_id_card(user, tid, chat_id):
    """siy 成功后把对方信息卡发进话题(先卡、后确认),只给自己看。
    查不到或发送失败时只记日志,不阻断 siy 流程。发完记 remember_relayed,
    防止它被当成用户的回复再转发给对方。每次 siy 成功都发一张新的。"""
    try:
        info = await fetch_id_info(user, chat_id)
    except Exception as e:
        C.log(f"siy 查信息卡失败 user={user.id}: {e!r}")
        return
    if not info:
        return
    try:
        im = await C.bot_client.send_message(
            C.GROUP_ID, info, reply_to=tid, parse_mode="html"
        )
        remember_relayed(tid, im.id)
    except Exception as e:
        C.log(f"siy 信息卡发进话题失败 user={user.id}: {e!r}")


async def handle_siy_command(topic_id, query):
    """处理 siy 名字:解析对方,开新话题,回确认(带话题直达链接)。
    query 已由调用方从消息里切出来(去空白);为空时显示用法。
    然后直接在新话题里打字就能私聊发给对方。开话题本身不给对方发任何消息,
    对方只在用户在新话题里打字后才收到私聊。
    名字支持:纯数字 ID、@用户名、裸用户名、显示名(搜本地会话+全局搜索)。"""
    query = (query or "").strip()

    async def note(msg):
        return await _topic_note(msg, topic_id)

    if not query:
        await note("用法: siy 对方名字 (用户名、ID 或显示名)\n"
                   "例: siy someone 或 siy 123456")
        return
    user, candidates = await resolve_siy_target(query)
    if user is not None:
        if str(user.id) in C.blocked:
            await note(f"⚠️ {display_name(user)}(ID {user.id}) 在拉黑名单里,"
                       "先 /unblock 再开话题")
            return
        try:
            tid, is_new = await ensure_topic(user)
        except Exception as e:
            await note(f"⚠️ 开话题失败: {e}")
            return
        uname = f"@{user.username}" if getattr(user, "username", None) else "(无用户名)"
        link = _topic_link(tid)
        verb = "已开新话题" if is_new else "已在旧话题继续"
        # 信息卡先发进话题,再发确认;查不到只开话题、不发卡、不阻断。
        await _send_id_card(user, tid, C.GROUP_ID)
        sent = await note(
            f"✅ {verb}: {display_name(user)} {uname} (ID {user.id})\n"
            f"点这里进入: {link}\n"
            "直接在那个话题里打字,就会私聊发给对方"
        )
        # 确认消息只是临时入口，到点自动删
        asyncio.create_task(_auto_delete_link(C.GROUP_ID, sent.id, delay=SIY_CONFIRM_DELETE_DELAY))
        C.log(f"siy 开话题 user={user.id} topic={tid} query={query!r}")
        return
    if candidates:
        lines = [f"找到 {len(candidates)} 个匹配,请用 @用户名或 ID 重新指定:"]
        for u in candidates[:10]:
            uname = f"@{u.username}" if getattr(u, "username", None) else "(无用户名)"
            lines.append(f"• {display_name(u)} {uname} ID {u.id}")
        lines.append("例: siy someone 或 siy 123456")
        await note("\n".join(lines))
        return
    await note(f"找不到 “{query}”,请确认对方的 @用户名、ID 或显示名是否正确")


async def handle_reply_siy(event):
    """回复 siy:在任何群里回复别人消息,只发 siy,就给被回复的人开/续话题私聊。
    有旧话题就在旧话题继续,没有就新建。成功后把群里那条 siy 原地改成话题链接,
    LINK_DELETE_DELAY 秒后自动删(点链接的动作检测不到,用定时删;中继群是公开群,
    链接留久了别人也能点进来)。确认(带话题直达链接)发进对方话题。自动跳转做不到
    (Telegram 没有让机器人/另一会话替你切界面的接口),确认里的链接点一下
    就进话题。
    返回 True 表示这条就是回复 siy 触发(不论后半段成败,调用方不再继续走
    正常流程);返回 False 表示不是有效的回复触发(调用方按原流程处理)。"""
    rt = event.message.reply_to
    # 必须是回复某条具体消息:话题里的普通消息只有 reply_to_top_id,
    # 没有 reply_to_msg_id,不能算回复。
    if rt is None or getattr(rt, "reply_to_msg_id", None) is None:
        return False
    try:
        replied = await event.get_reply_message()
    except Exception:
        return False
    if replied is None:
        return False
    # 话题创建服务消息不能作为回复对象
    if isinstance(getattr(replied, "action", None), MessageActionTopicCreate):
        return False
    try:
        sender = await replied.get_sender()
    except Exception:
        return False
    if sender is None or not isinstance(sender, User):
        return False  # 频道/群组本身、匿名管理员等不能私聊
    if getattr(sender, "bot", False) or sender.id == C.ME_ID:
        return False  # 机器人和自己不触发
    try:
        tid, is_new = await ensure_topic(sender)
        uname = f"@{sender.username}" if getattr(sender, "username", None) else "(无用户名)"
        verb = "已开新话题" if is_new else "已在旧话题继续"
        # 信息卡先发进话题,再发确认;查不到只开话题、不发卡、不阻断。
        await _send_id_card(sender, tid, event.chat_id)
        sent = await C.bot_client.send_message(
            C.GROUP_ID,
            f"✅ {verb}: {display_name(sender)} {uname} (ID {sender.id})\n"
            f"点这里进入: {_topic_link(tid)}\n"
            "直接在那个话题里打字,就会私聊发给对方",
            reply_to=tid,
        )
        remember_relayed(tid, sent.id)
        # 确认消息只是临时入口：点进话题后就没用了，到点自动删
        asyncio.create_task(_auto_delete_link(C.GROUP_ID, sent.id, delay=SIY_CONFIRM_DELETE_DELAY))
        # 把群里那条 siy 原地改成话题链接,LINK_DELETE_DELAY 秒后自动删,
        # 减少别人点进来的窗口。
        link_text = (
            f"✅ {'已开话题' if is_new else '旧话题'}: {display_name(sender)}\n"
            f"点这里进入: {_topic_link(tid)}"
        )
        try:
            await event.message.edit(link_text)
        except Exception as e:
            C.log(f"编辑 siy 触发消息失败,改删: {e!r}")
            try:
                await event.message.delete()
            except Exception:
                pass
        else:
            asyncio.create_task(
                _auto_delete_link(event.chat_id, event.message.id)
            )
        C.log(f"回复 siy 开话题 user={sender.id} topic={tid} chat={event.chat_id}")
    except Exception as e:
        # 开话题失败时触发消息留着(看得见没生效),只记日志
        C.log(f"回复 siy 处理失败 user={sender.id}: {e!r}")
    return True


async def backfill_user(user_id, note_topic_id):
    """解封后补查:把这个人之前被误判进垃圾话题/漏掉的私聊补进他的话题(2026-11-29)。"""
    try:
        entity = await C.user_client.get_entity(user_id)
    except Exception as e:
        await C.bot_client.send_message(
            C.GROUP_ID, f"⚠️ 补查失败,找不到这个人:{e}", reply_to=note_topic_id
        )
        return
    if entity is None:
        return
    try:
        topic_id, _ = await ensure_topic(entity)
    except Exception as e:
        await C.bot_client.send_message(
            C.GROUP_ID, f"⚠️ 补查建话题失败:{e}", reply_to=note_topic_id
        )
        return
    forwarded = set(C.fwd_map.values())
    msgs = []
    async for m in C.user_client.iter_messages(entity, limit=50):
        if m.out or getattr(m, "action", None) is not None:
            continue
        if m.id in forwarded:
            continue
        msgs.append(m)
    count = 0
    for m in reversed(msgs):
        try:
            await post_inbound(entity, m, topic_id)
            count += 1
        except Exception as e:
            C.log(f"补查补发失败 user={user_id} msg={m.id}: {e!r}")
    C.log(f"解封补查 user={user_id} 补发 {count} 条")
    await C.bot_client.send_message(
        C.GROUP_ID,
        f"🔍 已补查 {display_name(entity)} 的私聊,补发 {count} 条到他的话题"
        if count
        else f"🔍 已补查 {display_name(entity)} 的私聊,没有漏发的",
        reply_to=note_topic_id,
    )


async def execute_command(cmd, arg, user_id, topic_id):
    """在话题里执行的服务命令:/block /unblock [/unblock <ID>] /blocklist
    /unverify /lblock /lunblock [/lunblock <ID>] 及其别名 /本地屏蔽 /取消屏蔽
    (命令本身不会发给对方)。/blocklist、/unblock <ID>、/lunblock <ID> 在任意话题都能用。"""

    async def note(text):
        sent = await C.bot_client.send_message(C.GROUP_ID, text, reply_to=topic_id)
        remember_relayed(topic_id, sent.id)

    if cmd == "/blocklist":
        if not C.blocked:
            await note("🚫 拉黑名单是空的")
        else:
            lines = ["🚫 拉黑名单:"]
            for uid, info in C.blocked.items():
                local = " (本地)" if info.get("local") else ""
                lines.append(f"• {info.get('name', '?')}(ID {uid}) {info.get('at', '')}{local}")
            lines.append("解除:全拉黑用 /unblock,本地屏蔽用 /lunblock(都在对方话题里发;带 ID 的 /unblock <ID> 在任意话题都能用)")
            await note("\n".join(lines))
        return
    if cmd == "/unblock" and arg and str(arg).isdigit():
        arg = str(arg)
        if arg in C.blocked:
            info = C.blocked.pop(arg)
            # B3 修复:解封同时清掉隔离记录,不然对方下条消息仍进隔离。
            C.quarantined.pop(arg, None)
            C.save_json(C.STATE_PATH, C.state)
            await unblock_user(int(arg))
            await note(
                f"✅ 已解除拉黑 {info.get('name', '')}(ID {arg}),"
                "对方已移出 Telegram 黑名单,私聊会重新转发进来"
            )
            C.log(f"解除拉黑 user={arg}")
            await backfill_user(int(arg), topic_id)
        else:
            await note(f"ℹ️ ID {arg} 不在拉黑名单里")
        return
    if cmd in ("/lunblock", "/取消屏蔽") and arg and str(arg).isdigit():
        arg = str(arg)
        info = C.blocked.get(arg)
        if info is None:
            await note(f"ℹ️ ID {arg} 不在拉黑名单里")
        elif not info.get("local"):
            await note(f"ℹ️ ID {arg} 是 /block 全拉黑的(Telegram 官方也拉黑了),请用 /unblock {arg} 解除")
        else:
            C.blocked.pop(arg)
            C.save_json(C.STATE_PATH, C.state)
            await note(f"✅ 已取消本地屏蔽 {info.get('name', '')}(ID {arg}),对方的私聊会重新转发进来")
            C.log(f"取消本地屏蔽 user={arg}")
        return
    if not user_id:
        await note("⚠️ 请在某个陌生人的话题里发这个命令")
        return
    key = str(user_id)
    if cmd == "/block":
        name = key
        try:
            entity = await C.user_client.get_entity(user_id)
            if entity is not None:
                name = display_name(entity)
        except Exception:
            pass
        C.blocked[key] = {"name": name, "at": time.strftime("%Y-%m-%d %H:%M")}
        # B3 修复:拉黑同时清掉隔离记录,不然解封后对方仍卡在隔离里。
        C.quarantined.pop(key, None)
        C.save_json(C.STATE_PATH, C.state)
        await block_user(user_id)
        await note(
            f"🚫 已拉黑 {name}(ID {user_id})\n"
            "对方已拉入 Telegram 官方黑名单,无法再给你发消息。\n"
            "这个话题 3 秒后自动删除。解除:在任意话题发 "
            f"/unblock {user_id}"
        )
        asyncio.create_task(_delete_topic_later(user_id))
        C.log(f"拉黑 user={user_id}")
    elif cmd == "/unblock":
        if key in C.blocked:
            info = C.blocked.pop(key)
            # B3 修复:解封同时清掉隔离记录,不然对方下条消息仍进隔离,不进新话题。
            C.quarantined.pop(key, None)
            C.save_json(C.STATE_PATH, C.state)
            await unblock_user(user_id)
            await note(
                f"✅ 已解除拉黑 {info.get('name', '')}(ID {user_id}),"
                "对方已移出 Telegram 黑名单,私聊会重新转发进来"
            )
            C.log(f"解除拉黑 user={user_id}")
            await backfill_user(user_id, topic_id)
        else:
            await note("ℹ️ 这个人不在拉黑名单里")
    elif cmd == "/unverify":
        # 取消验证:把对方从 verified/initiated 名单里拿掉,删话题,下次私聊重新触发验证。
        was_verified = key in C.verified
        C.verified.pop(key, None)
        C.initiated.pop(key, None)
        _deleted, del_err = await delete_user_topic(user_id)
        C.save_json(C.STATE_PATH, C.state)
        if not was_verified and not _deleted:
            await note("ℹ️ 这个人本来就没验证过，也没有话题")
        else:
            topic_line = "话题已删除" if del_err is None else f"话题未能自动删除(删话题失败:{del_err}，{_delete_topic_hint()})"
            await C.bot_client.send_message(
                C.GROUP_ID,
                f"✅ 已取消验证 (ID {user_id})，{topic_line}\n对方下次私聊会重新触发验证。",
            )
        C.log(f"手动取消验证 user={user_id} was_verified={was_verified}")
    elif cmd in ("/lblock", "/本地屏蔽"):
        # 本地屏蔽:只加本地名单+删话题,不调 Telegram 官方拉黑(对方仍能发私聊,但中继直接丢弃)。
        name = key
        try:
            entity = await C.user_client.get_entity(user_id)
            if entity is not None:
                name = display_name(entity)
        except Exception:
            pass
        if name == key:
            name = (C.blocked.get(key) or {}).get("name") or key
        C.blocked[key] = {"name": name, "at": time.strftime("%Y-%m-%d %H:%M"), "local": True}
        C.quarantined.pop(key, None)
        C.save_json(C.STATE_PATH, C.state)
        _deleted, del_err = await delete_user_topic(user_id)
        topic_line = "话题已删除" if del_err is None else f"话题未能自动删除(删话题失败:{del_err}，{_delete_topic_hint()})"
        await C.bot_client.send_message(
            C.GROUP_ID,
            f"🚫 已本地屏蔽 {name}(ID {user_id})，{topic_line}\n"
            "对方仍能发私聊，但中继会直接丢弃，不再转发。\n"
            "取消：在任意话题发 /lunblock "
            f"{user_id}\n"
            "（与 /block 的区别：/block 还会调 Telegram 官方拉黑，对方发不出消息）",
        )
        C.log(f"本地屏蔽 user={user_id}")
    elif cmd in ("/lunblock", "/取消屏蔽"):
        info = C.blocked.get(key)
        if info is None:
            await note("ℹ️ 这个人不在屏蔽名单里")
        elif not info.get("local"):
            await note("ℹ️ 这个人是 /block 全拉黑的（Telegram 官方也拉黑了），请用 /unblock 解除")
        else:
            C.blocked.pop(key)
            C.save_json(C.STATE_PATH, C.state)
            await note(f"✅ 已取消本地屏蔽 {info.get('name', '')}(ID {user_id})，对方的私聊会重新转发进来")
            C.log(f"取消本地屏蔽 user={user_id}")


async def quarantine_command(topic_id, target_id, cmd):
    """在隔离复查话题里对某个被隔离的人执行命令:/block <id> /unblock <id> /release <id>
    返回 True/False(按钮处理时用它决定要不要标 ✔ 已处理)。"""

    async def note(msg):
        sent = await C.bot_client.send_message(C.GROUP_ID, msg, reply_to=topic_id)
        remember_relayed(topic_id, sent.id)

    key = str(target_id)
    if cmd == "/block":
        name = key
        try:
            entity = await C.user_client.get_entity(target_id)
            if entity is not None:
                name = display_name(entity)
        except Exception:
            pass
        C.blocked[key] = {"name": name, "at": time.strftime("%Y-%m-%d %H:%M")}
        C.quarantined.pop(key, None)
        C.save_json(C.STATE_PATH, C.state)
        # 与话题里 /block 一致：同时调 Telegram 官方拉黑。
        await block_user(target_id)
        await note(f"🚫 已拉黑 {name}(ID {target_id}),之后的消息不再转发")
        _deleted, del_err = await delete_user_topic(target_id)
        if del_err is not None:
            await note(f"⚠️ 话题未能自动删除（删话题失败：{del_err}）。{_delete_topic_hint()}")
        C.log(f"隔离话题拉黑 user={target_id}")
        return True
    elif cmd == "/unblock":
        if key in C.blocked:
            info = C.blocked.pop(key)
            # B3 修复:解封同时清掉隔离记录,不然对方下条消息仍进隔离。
            C.quarantined.pop(key, None)
            C.save_json(C.STATE_PATH, C.state)
            # 与 /block 对称：同时调 Telegram 官方解除拉黑，否则对方仍被官方拉黑、消息发不过来。
            await unblock_user(target_id)
            await note(f"✅ 已解除拉黑 {info.get('name', '')}(ID {target_id})")
            C.log(f"隔离话题解除拉黑 user={target_id}")
            return True
        else:
            await note("ℹ️ 这个人不在拉黑名单里")
            return False
    elif cmd == "/release":
        if key not in C.quarantined:
            await note("ℹ️ 这个人不在隔离名单里")
            return False
        info = C.quarantined.pop(key)
        C.save_json(C.STATE_PATH, C.state)
        try:
            entity = await C.user_client.get_entity(target_id)
        except Exception:
            entity = None
        if entity is None:
            await note(f"⚠️ 找不到用户 {target_id},放行失败")
            C.quarantined[key] = info
            C.save_json(C.STATE_PATH, C.state)
            return False
        try:
            tid, _ = await ensure_topic(entity)
        except Exception as e:
            await note(f"⚠️ 建正常话题失败:{e}")
            C.quarantined[key] = info
            C.save_json(C.STATE_PATH, C.state)
            return False
        await note(
            f"✅ 已放行 {info.get('name', '')}(ID {target_id}),"
            f"已建正常话题,之后的消息正常中继"
        )
        C.log(f"隔离放行 user={target_id} topic={tid}")
        return True


# ---------- 陌生人人机验证(2026-12-09,合并自上游) ----------
# 默认 stranger_mode=report,本节全部不走,现行行为不变。
# 用户把 relay.json 里的 stranger_mode 改成 verify 后才生效:陌生人私聊先发验证消息,
# 对方发任意表情包、或回复 verify_keyword 才放行;超时未验证,消息直接丢掉。
# "表情包"指贴纸、GIF、视频贴纸三类(2026-12-09 修复:原来只认 message.sticker,
# GIF 和视频贴纸都不算,有人发表情通不过);两步验证(2026-12-09 改回):
# 触发验证的那条消息本身不算通过,对方必须再发一张表情包/表情符号或回复关键词才算通过。
# 注意:上游 2026-12-09 已去掉验证按钮(只认表情包/关键词),本地版同样不发按钮,
# 所以不需要 on_user_callback(上游留着它只是为了兼容旧按钮消息)。


def _verify_timeout_mins():
    """验证等待分钟数(默认 600 秒 = 10 分钟),至少 1 分钟。"""
    return max(1, int(getattr(C, "verify_timeout", 600) or 600) // 60)


def _verify_keyword():
    """验证关键词(默认空=只认表情包);填了则"表情包或回复关键词"二选一。"""
    return (getattr(C, "verify_keyword", "") or "").strip()


def _verify_pass_text(message):
    """这条文本是不是验证关键词(关键词为空时永远 False)。"""
    kw = _verify_keyword()
    if not kw:
        return False
    txt = (getattr(message, "text", "") or "").strip()
    return bool(txt) and txt.lower() == kw.lower()


def _text_is_emoji_only(message):
    """这条文本是不是纯表情符号(键盘上直接发的 emoji、动画表情、自定义表情)。
    纯文本 emoji 不是贴纸也不是 document,原来不算通过——陌生人从键盘发表情就卡住了
    (2026-12-09 日志里多条"未通过"全是 sticker=False gif=False doc=False 的纯文本)。
    判定:去掉空白后每个字符都得是符号类(So/Sk 等)或 ZWJ/变体选择符/按键符,字母数字汉字标点都不算。"""
    txt = (getattr(message, "text", "") or "").strip()
    if not txt:
        return False
    import unicodedata
    for ch in txt:
        if ch in ("\u200d", "\ufe0f", "\u20e3"):
            continue
        if unicodedata.category(ch).startswith("S"):
            continue
        return False
    return True


def _verify_pass_message(message):
    """这条消息能不能通过验证:贴纸、GIF、视频贴纸、纯表情符号文本都算。
    用户说的"表情"常指这几类,而 Telethon 的 message.sticker 只认静态/动态贴纸,
    GIF 是 document、视频贴纸是 video_sticker,原来都不算——这就是 2026-12-09 有人发表情却通不过的原因。
    键盘直接发的 emoji 是纯文本,2026-12-09 晚补上(_text_is_emoji_only)。"""
    if getattr(message, "sticker", None) is not None:
        return True
    if getattr(message, "gif", None) is not None:
        return True
    if _text_is_emoji_only(message):
        return True
    doc = getattr(message, "document", None)
    if doc is not None:
        for attr in getattr(doc, "attributes", []) or []:
            if attr.__class__.__name__ == "DocumentAttributeVideo" and getattr(attr, "video_sticker", False):
                return True
    return False


def _verify_needed(sender, key):
    """陌生人是否需要人机验证:联系人/已有话题/已验证/本号主动聊过/正在验证都不需要。"""
    if is_contact_user(sender):
        return False
    if key in C.topics:
        return False
    if key in C.verified or key in C.initiated:
        return False
    if key in C.pending_verify:
        return False
    return True


async def start_verification(sender, msg):
    """给陌生人发验证消息,对方发任意表情包或回复关键词才算通过。
    验证期间对方的消息先攒起来,通过后一次性转发;验证消息发不出去返回 False,调用方按正常流程走。"""
    key = str(sender.id)
    kw = _verify_keyword()
    mins = _verify_timeout_mins()
    if kw:
        hint = f"请发任意一张表情包，或回复 {kw} 完成验证。"
    else:
        hint = "请发任意一张表情包完成验证。"
    verify_text = (
        "你好，我是私聊助手。\n"
        "陌生人私聊需要先验证你是真人。\n"
        f"{hint}\n"
        f"{mins} 分钟内不验证，这条消息会被直接丢掉。"
    )
    pending = {"sender": sender, "msg_id": None, "msgs": [msg], "at": time.time()}
    C.pending_verify[key] = pending
    try:
        sent = await C.user_client.send_message(sender.id, verify_text)
        if sent is not None and getattr(sent, "id", None):
            pending["msg_id"] = sent.id
    except Exception as e:
        C.log(f"发送验证消息失败 user={sender.id}: {e!r}")
        # B1 修复(2026-12-10):提示发不出去就别攒消息——pending 残留会让陌生人
        # 后续消息卡在验证等待里(提示根本没发出去),文字消息等 10 分钟超时被丢弃。
        # 清掉 pending 后调用方按正常流程转发,对方下条消息也不再进验证队列。
        C.pending_verify.pop(key, None)
        return False
    try:
        await maybe_archive(sender, verbose=False)
    except Exception:
        pass
    # 验证期间不打扰:静音(不响铃、不推送)+标已读(角标消失)。
    # 通过后 _handle_verify_callback 会取消静音;超时未通过则一直静音,直到对方通过。
    await _mute_dm(sender, mute=True)
    await _mark_dm_read(sender.id, msg.id)
    C.log(f"陌生人开始验证 user={sender.id}")
    return True


async def _handle_verify_callback(user_id):
    """验证通过:记入 verified 名单,编辑验证消息,按顺序转发验证期间攒下的消息。
    注意:验证通过不做广告打分(上游同样如此)——验证本身就是真人证明。
    B2 修复(2026-12-10):先建好话题再清 pending;建话题失败时 pending 不动,
    攒下的消息不丢,对方再发表情/关键词会重新触发回调重试。"""
    key = str(user_id)
    pending = C.pending_verify.get(key)
    if pending is None:
        return
    sender = pending.get("sender")
    msg_id = pending.get("msg_id")
    # 先取用户信息、建话题:建失败直接返回,pending 保留,攒下的消息不丢。
    try:
        entity = await C.user_client.get_entity(user_id)
    except Exception:
        entity = sender
    if entity is None:
        C.log(f"验证通过后取用户信息失败 user={user_id}，pending 保留待重试")
        return
    try:
        topic_id, _ = await ensure_topic(entity)
    except Exception as e:
        C.log(f"验证通过后建话题失败 user={user_id}: {e!r}，pending 保留待重试")
        return
    # 话题建好了,再记 verified、改提示、转发攒下的消息,最后清 pending。
    C.pending_verify.pop(key, None)
    C.verified[key] = {"at": time.time()}
    C.save_json(C.STATE_PATH, C.state)
    if msg_id:
        try:
            await C.user_client.edit_message(user_id, msg_id, "✅ 验证通过，你的消息已转发。")
        except Exception as e:
            C.log(f"编辑验证消息失败 user={user_id}: {e!r}")
    try:
        await maybe_rename_topic(entity, topic_id)
    except Exception as e:
        C.log(f"验证通过后重命名话题失败 user={user_id}: {e!r}")
    for m in pending.get("msgs", []):
        try:
            await post_inbound(entity, m, topic_id)
        except Exception as e:
            C.log(f"验证通过后转发失败 user={user_id} msg={getattr(m, 'id', '?')}: {e!r}")
    try:
        await maybe_archive(entity, verbose=False)
    except Exception:
        pass
    # 验证通过了,取消静音,恢复正常提醒(归档保持不变,还是走话题看消息)。
    await _mute_dm(entity, mute=False)


async def _verify_sweeper():
    """每 60 秒扫一次:验证超时的陌生人作废,验证消息改成过期提示,攒下的消息直接丢掉。"""
    while True:
        await asyncio.sleep(60)
        try:
            timeout = int(getattr(C, "verify_timeout", 600) or 600)
            now = time.time()
            for key in list(C.pending_verify.keys()):
                pending = C.pending_verify.get(key)
                if pending is None:
                    continue
                if now - pending.get("at", now) < timeout:
                    continue
                C.pending_verify.pop(key, None)
                try:
                    msg_id = pending.get("msg_id")
                    if msg_id:
                        mins = _verify_timeout_mins()
                        await C.user_client.edit_message(
                            int(key), msg_id, f"⏰ 验证已过期（{mins} 分钟内未验证），如需联系请重新发送消息。"
                        )
                except Exception as e:
                    C.log(f"验证超时编辑过期提示失败 user={key}: {e!r}")
                C.log(f"验证超时 user={key},已丢弃")
        except Exception as e:
            C.log(f"验证巡检异常: {e!r}")


async def handle_topics_command(from_topic_id):
    """列出当前已有话题,带直达链接。
    只列"确实有话题"的陌生人:已拉黑的(本地名单或 Telegram 官方)不列,点进去也没用;
    列表消息 5 分钟后自动删除,避免过期链接误导。"""
    try:
        res = await C.user_client(GetBlockedRequest(offset=0, limit=100))
        blocked_ids = {int(u.id) for u in getattr(res, "blocked", [])}
    except Exception as e:
        C.log(f"取官方拉黑名单失败: {e!r}")
        blocked_ids = set()
    existing = None
    try:
        found = set()
        offset_date = None
        offset_id = 0
        offset_topic = 0
        while True:
            res = await C.user_client(GetForumTopicsRequest(
                peer=C.GROUP_ID, offset_date=offset_date,
                offset_id=offset_id, offset_topic=offset_topic, limit=100))
            batch = getattr(res, "topics", []) or []
            if not batch:
                break
            for t in batch:
                found.add(t.id)
            if len(batch) < 100:
                break
            last = batch[-1]
            offset_date = getattr(last, "date", None)
            offset_id = getattr(last, "id", 0)
            offset_topic = getattr(last, "id", 0)
        existing = found
    except Exception as e:
        C.log(f"取话题列表失败: {e!r}")
        existing = None
    items = []
    for key, tid in C.topics.items():
        uid = int(key)
        if key in C.blocked or uid in blocked_ids:
            continue
        if existing is not None and tid not in existing:
            continue
        items.append((tid, uid))
    items.sort()
    if not items:
        text = "📋 还没有话题"
    else:
        lines = ["📋 话题列表:"]
        for tid, uid in items:
            name = C.titles.get(str(uid)) or str(uid)
            uname = ""
            try:
                entity = await C.user_client.get_entity(uid)
                if entity is not None:
                    name = display_name(entity) or name
                    if getattr(entity, "username", None):
                        uname = f" @{entity.username}"
            except Exception:
                pass
            lines.append(f"◆ {name}{uname} (ID {uid})\n{_topic_link(tid)}")
        text = "\n".join(lines)
    try:
        kwargs = {"reply_to": from_topic_id} if int(from_topic_id) != 1 else {}
        sent = await C.bot_client.send_message(C.GROUP_ID, text, **kwargs)
        asyncio.create_task(_delete_later(C.bot_client, [sent.id], 300))
    except Exception as e:
        C.log(f"发话题列表失败: {e!r}")


async def on_bot_callback(event):
    """处理机器人按钮点击:隔离复查按钮(q:block/q:release)和新话题信息卡按钮(t:block)。
    只有本号主人能点;点完后在原消息上标 ✔ 已处理并去掉按钮。
    注意:按钮里只有"拉黑"和"放行",没有"拉黑+举报"(上游的举报动作依赖已删的举报命令和共享黑名单)。"""
    if event.sender_id != C.ME_ID:
        try:
            await event.answer("只有主人能点这个")
        except Exception:
            pass
        return
    try:
        data = (event.data or b"").decode("utf-8", "ignore")
    except Exception:
        return
    parts = data.split(":")
    if len(parts) != 3 or not parts[2].isdigit():
        return
    kind, action, uid = parts[0], parts[1], int(parts[2])
    label = ""
    try:
        if kind == "t" and action == "block":
            # 新话题信息卡上的拉黑:与 /block 一致(官方拉黑+删话题),确认发到 General(话题马上要删)。
            name = str(uid)
            try:
                entity = await C.user_client.get_entity(uid)
                if entity is not None:
                    name = display_name(entity)
            except Exception:
                pass
            if name == str(uid):
                name = (C.blocked.get(str(uid)) or {}).get("name") or name
            C.blocked[str(uid)] = {"name": name, "at": time.strftime("%Y-%m-%d %H:%M")}
            C.save_json(C.STATE_PATH, C.state)
            await block_user(uid)
            _deleted, del_err = await delete_user_topic(uid)
            topic_line = "话题已删除" if del_err is None else f"话题未能自动删除(删话题失败:{del_err}，{_delete_topic_hint()})"
            await C.bot_client.send_message(
                C.GROUP_ID,
                f"🚫 已拉黑 {name}(ID {uid})，{topic_line}\n"
                "对方已拉入 Telegram 官方黑名单，无法再给你发消息。\n"
                f"解除：在任意话题发 /unblock {uid}",
            )
            C.log(f"信息卡按钮拉黑 user={uid}")
            label = "已拉黑"
        elif kind == "q" and action in ("block", "release"):
            topic_id = C.state.get("spam_topic")
            if topic_id is None:
                await event.answer("隔离话题不存在")
                return
            ok = await quarantine_command(topic_id, uid, "/block" if action == "block" else "/release")
            if not ok:
                await event.answer("处理失败,看隔离话题里的提示")
                return
            label = "已拉黑" if action == "block" else "已放行"
        else:
            return
        try:
            await event.answer(label)
        except Exception:
            pass
        # 在原消息上标已处理并去掉按钮,避免重复点。
        try:
            msg = await event.get_message()
            if msg is not None:
                old = msg.text or ""
                await C.bot_client.edit_message(
                    C.GROUP_ID, msg.id, text=old + f"\n✔ {label}", buttons=None,
                )
        except Exception as e:
            C.log(f"按钮消息标已处理失败: {e!r}")
    except Exception as e:
        C.log(f"按钮处理失败 data={data!r}: {e!r}")
        try:
            await event.answer(f"处理失败:{e}")
        except Exception:
            pass


# ---------- 事件 ----------

async def on_user_incoming(event):
    if not event.is_private:
        return
    sender = await event.get_sender()
    if sender is None:
        return
    if sender.id == C.BOT_ID:
        # 机器人转发来的媒体(话题回复的中转)
        if getattr(event.message, "fwd_from", None) is not None:
            await C.outbound_q.put(event.message)
        return
    if getattr(sender, "bot", False):
        return
    if sender.id in C.IGNORE_IDS:
        return
    is_contact = is_contact_user(sender)
    if not is_contact:
        mark_archive_dirty(sender.id)
    if str(sender.id) in C.blocked:
        C.log(f"已拉黑,丢弃私聊 user={sender.id}")
        return
    if is_replay(event.message):
        C.log(f"跳过重放的旧私聊 user={sender.id} msg={event.message.id}")
        return
    key = str(sender.id)
    is_new = key not in C.topics
    # 陌生人人机验证(stranger_mode=verify 才走;默认 report 不走,现行行为不变)。
    if getattr(C, "stranger_mode", "report") == "verify":
        if key in C.pending_verify:
            # 验证期间的消息先攒起来、标已读(角标一直是 0);通过的那条也一样,
            # 这样即使建话题失败(pending 保留待重试)角标也不会冒出来。
            # (2026-12-09:通过的那张表情丢了,就是"第一次通过后联系人显示1未读"的原因。)
            C.pending_verify[key]["msgs"].append(event.message)
            await _mark_dm_read(sender.id, event.message.id)
            if _verify_pass_text(event.message) or _verify_pass_message(event.message):
                await _handle_verify_callback(sender.id)
                return
            C.log(f"验证等待中 user={sender.id} 未通过: sticker={getattr(event.message, 'sticker', None) is not None} gif={getattr(event.message, 'gif', None) is not None} doc={getattr(event.message, 'document', None) is not None} emoji={_text_is_emoji_only(event.message)}")
            return
        if _verify_needed(sender, key):
            if await start_verification(sender, event.message):
                # 两步验证(2026-12-09 用户改回):触发验证的那条消息本身不算通过,
                # 对方必须再发一张表情包/表情符号才算通过(第一条只触发,不算数)。
                return
            # 验证消息发不出去,按正常流程转发,不丢消息。
    # 广告打分只针对陌生人(联系人不打分);已被隔离的发信人直接进隔离复查。
    score, reasons = (0, [])
    if not is_contact:
        score, reasons = ad_score(event.message, is_new)
    if key in C.quarantined or (not is_contact and score >= _ad_threshold()):
        # 折中档:高分走现行自动拉黑+归档,中分进隔离复查(不自动拉黑)。
        if not is_contact and score >= _ad_block_threshold() and key not in C.quarantined:
            # 先把消息送进垃圾话题;送不进去就回落隔离复查,不要直接 return 丢消息。
            forwarded = False
            try:
                topic_id = await ensure_spam_topic()
                await _forward_spam(sender, event.message.id, topic_id)
                forwarded = True
                C.log(f"垃圾私聊 user={sender.id} -> spam topic={topic_id} msg={event.message.id}")
            except Exception as e:
                C.log(f"垃圾转发失败 user={sender.id}: {e!r},回落隔离复查")
            if forwarded:
                # 消息已在垃圾话题里,拉黑/归档失败只记日志,不影响消息本身。
                try:
                    if key not in C.blocked:
                        C.blocked[key] = {"name": display_name(sender), "at": time.strftime("%Y-%m-%d %H:%M")}
                        C.save_json(C.STATE_PATH, C.state)
                        await block_user(sender.id)
                        C.log(f"垃圾匹配(高分 {score}),自动拉黑 user={sender.id}")
                    await maybe_archive(sender)
                    await delete_user_topic(sender.id)
                except Exception as e:
                    C.log(f"高分拉黑/归档失败 user={sender.id}: {e!r}")
                return
            # 转发失败:往下走隔离复查;隔离也失败时再按正常流程转发,不丢消息。
        if await quarantine_message(sender, event.message, score, reasons):
            return
        # 隔离失败(比如话题创建失败)时按正常流程转发,不丢消息。
    try:
        topic_id, _ = await ensure_topic(sender)
        await maybe_rename_topic(sender, topic_id)
        try:
            await post_inbound(sender, event.message, topic_id)
        except Exception:
            # 话题在验活和发送之间被删了:清掉映射重建一次再发,本条不丢
            key = str(sender.id)
            if C.topics.get(key) == topic_id:
                del C.topics[key]
                C.save_json(C.STATE_PATH, C.state)
            topic_id, _ = await ensure_topic(sender)
            await post_inbound(sender, event.message, topic_id)
        await maybe_archive(sender, verbose=False)  # 保持归档
    except Exception as e:
        C.log(f"发话题失败 user={getattr(sender, 'id', '?')}: {e!r}")


async def on_bot_incoming(event):
    msg = event.message
    if event.is_private:
        sender = await event.get_sender()
        if sender is not None and sender.id == C.ME_ID:
            if getattr(msg, "fwd_from", None) is not None:
                await C.inbound_q.put(msg)
        return
    if event.chat_id != C.GROUP_ID:
        return
    if getattr(msg, "action", None) is not None:
        return
    if msg.id in C.skip_bot_relay:
        C.skip_bot_relay.discard(msg.id)
        return
    sender = await event.get_sender()
    if sender is None or sender.id != C.ME_ID:
        return
    if is_replay(msg):
        return  # 重放的旧回复不重发给对方
    rt = msg.reply_to
    topic_id = None
    if rt is not None:
        topic_id = getattr(rt, "reply_to_top_id", None) or (
            msg.reply_to_msg_id if getattr(rt, "forum_topic", False) else None
        )
    if not topic_id:
        topic_id = 1  # General 话题的消息没有 reply_to 头,按话题 1 处理(仅 /dm、/reload、siy 命令)
    text0 = (msg.text or "").strip()
    first = text0.split()[0].split("@")[0].lower() if text0.split() else ""
    # /dm 命令(在任意话题、群组里都能触发,含 /dm@botname 形式);dm_enabled=false 时只提示、不执行、不转发。
    if first == "/dm":
        if not getattr(C, "dm_enabled", True):
            try:
                note = await C.bot_client.send_message(
                    C.GROUP_ID, "⚠️ 主动私聊已关闭（relay.json 里把 dm_enabled 设为 true 开启）",
                    reply_to=int(topic_id) if int(topic_id) != 1 else None,
                )
                asyncio.create_task(_delete_later(C.bot_client, [note.id], 10))
            except Exception:
                pass
            return
        asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
        await handle_dm_command(msg, text0, int(topic_id))
        return
    if first == "/reload":
        asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
        ok, info = await C.request_reload()
        await C.bot_client.send_message(
            C.GROUP_ID,
            "✅ 逻辑已热重载" if ok else f"⚠️ 热重载失败,仍用旧逻辑:{info}",
            reply_to=int(topic_id) if int(topic_id) != 1 else None,
        )
        return
    if first == "/topics":
        asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
        await handle_topics_command(int(topic_id))
        return
    # siy 指令:在群里任何话题发 "siy 对方名字",开新话题私聊对方(不转发给任何人)。
    # 严格锚定:只有整条消息以 siy + 空白开头才触发,前面带任何字符都不触发。
    # siy_enabled=false 时只提示、不执行、不转发(否则原文会被当成普通回复发给对方)。
    m = SIY_CMD_RE.match(text0)
    if m or text0.lower() == "siy":
        if not getattr(C, "siy_enabled", True):
            try:
                note = await C.bot_client.send_message(
                    C.GROUP_ID, "⚠️ siy 开话题已关闭（relay.json 里把 siy_enabled 设为 true 开启）",
                    reply_to=int(topic_id) if int(topic_id) != 1 else None,
                )
                asyncio.create_task(_delete_later(C.bot_client, [note.id], 10))
            except Exception:
                pass
            return
        # 裸 siy 又是回复某条消息时,交给 on_user_outgoing 的回复 siy 处理,
        # 这里不再发用法提示,避免一次触发两条。
        if not m:
            _rt = getattr(msg, "reply_to", None)
            if _rt is not None and getattr(_rt, "reply_to_msg_id", None) is not None:
                return
        asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
        if m:
            await handle_siy_command(topic_id, m.group(1))
        else:
            await handle_siy_command(topic_id, "")
        return
    if C.state.get("pending_dm") and int(topic_id) == 1:
        # 刚点过 /dm 没给用户名:用户在 General 直接发用户名,按 /dm 走(2026-11-30)
        _t = text0.strip()
        _u = _t[1:] if _t.startswith("@") else _t
        if _u and " " not in _u and "\n" not in _u and (
            (_u.isdigit() and len(_u) >= 7)
            or (5 <= len(_u) <= 32 and all(c.isalnum() or c == "_" for c in _u))
        ):
            _pid = C.state.pop("pending_dm_msg", None)
            if _pid:
                try:
                    await C.bot_client.delete_messages(C.GROUP_ID, [_pid])
                except Exception:
                    pass
            await handle_dm_command(msg, "/dm " + _t, 1)
        return
    # 隔离复查话题里的带 ID 命令:/block <id> /unblock <id> /release <id>
    # 命令也要去 @机器人名后缀(隔离话题里发的命令常带后缀,之前没去会识别失败)。
    if topic_id == C.state.get("spam_topic"):
        parts = text0.split()
        qcmd = parts[0].split("@")[0].lower() if parts else ""
        if len(parts) == 2 and qcmd in ("/block", "/unblock", "/release") \
                and parts[1].isdigit():
            asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
            await quarantine_command(topic_id, int(parts[1]), qcmd)
            return
    user_id = None
    for uid, tid in C.topics.items():
        if int(tid) == int(topic_id):
            user_id = int(uid)
            break
    text = (msg.text or "").strip()
    if text.startswith("."):
        return  # MiBot 命令
    parts = text.split()
    cmd = parts[0].split("@")[0].lower() if parts else ""
    arg = parts[1] if len(parts) > 1 else None
    media = getattr(msg, "media", None)
    if isinstance(media, MessageMediaWebPage):
        media = None
    if not media and cmd in ("/block", "/unblock", "/blocklist", "/unverify", "/lblock", "/lunblock", "/本地屏蔽", "/取消屏蔽"):
        asyncio.create_task(_delete_later(C.user_client, [msg.id], 1))
        await execute_command(cmd, arg, user_id, int(topic_id))
        return
    if user_id is None:
        return  # Muse 空间等其他话题,不碰
    try:
        await send_outbound(msg, user_id, int(topic_id))
    except Exception as e:
        C.log(f"回复失败 topic={topic_id} user={user_id}: {e!r}")
        try:
            err = await C.bot_client.send_message(
                C.GROUP_ID, f"⚠️ 回复发送失败:{e}", reply_to=int(topic_id)
            )
            remember_relayed(topic_id, err.id)
        except Exception:
            pass
        return
    # 回复发出后保持归档:本号的回复发送会把私聊带回主列表,发出后立即补归档。
    # 先记脏标记:这次回复就是新活动,不能靠"最近归档过"跳过。
    try:
        entity = await C.user_client.get_entity(user_id)
        if entity is not None:
            mark_archive_dirty(user_id)
            await maybe_archive(entity, verbose=False)
    except Exception:
        pass


async def on_user_outgoing(event):
    """号端发出的消息:群里只处理回复 siy;私聊只记一笔主动私聊。
    该触发只在群里生效;中继群话题里的正常回复由机器人侧处理。
    私聊消息只记一笔:本号从任何设备主动给某人发过私聊,记下来,对方下次私聊不用验证(上游机制)。
    已有话题/已验证/正在验证的人本来就免验证,不重复记;验证消息本身发给正在验证的人,也不记。"""
    if event.is_private:
        try:
            peer = event.chat_id
            if peer is not None:
                key = str(peer)
                if key not in C.topics and key not in C.verified and key not in C.pending_verify:
                    C.initiated[key] = {"at": time.time()}
                    C.save_json(C.STATE_PATH, C.state)
        except Exception as e:
            C.log(f"记录主动私聊失败: {e!r}")
        return
    if not event.is_group:
        return
    if is_replay(event.message):
        return
    text = (event.message.text or "").strip()
    # 回复 siy:群里回复别人消息只发 siy,给被回复人开/续话题。
    # siy_enabled=false 时不触发(消息原样留在群里,不做任何事)。
    if getattr(C, "siy_enabled", True) and text.lower() == "siy":
        if await handle_reply_siy(event):
            return
        return


# ---------- 消息编辑 / 删除同步(2026-12-01):私聊 <-> 话题双向同步 ----------
# 只同步“对方私聊 <-> 该人话题”这一对;General、垃圾/隔离话题、机器人自己的提示不碰。
# 任何一步失败只记日志,绝不抛异常;找不到映射就静默跳过。
# 不新增 ctx 字段、不改 state 结构、不动 fwd_map / sent_map / relayed 之外的状态、不发新消息。

def _edit_text_and_media(msg):
    """取编辑后消息的文本(说明)和媒体(网页预览按无媒体处理,与现行转发一致)。"""
    text = getattr(msg, "text", None) or ""
    media = getattr(msg, "media", None)
    if isinstance(media, MessageMediaWebPage):
        media = None
    return text, media


async def _edit_message_safe(client, peer, msg_id, text, media):
    """编辑一条已发消息:有媒体先尝试连媒体一起改,失败再只改文本/说明;都失败记日志。
    返回 True/False(是否改成功)。绝不抛异常。"""
    if media is not None:
        try:
            await client.edit_message(peer, msg_id, file=media, text=text or None)
            return True
        except Exception as e:
            C.log(f"编辑消息改媒体失败,改只改文本 msg={msg_id}: {e!r}")
    try:
        await client.edit_message(peer, msg_id, text)
        return True
    except Exception as e:
        C.log(f"编辑消息失败 msg={msg_id}: {e!r}")
        return False


async def _find_dm_owner(dm_id):
    """找到私聊消息 dm_id 属于 C.topics 里的哪个用户。
    MessageDeleted 不带话题,映射里也不存 user,所以逐个用户查这条消息在不在他私聊里;
    私聊消息 ID 按对话自增、不同人可能撞号,必须唯一匹配才认,
    多匹配/零匹配都返回 None(宁可不同步,也不误删)。"""
    matches = []
    for uid in list(C.topics.keys()):
        try:
            msgs = await C.user_client.get_messages(int(uid), ids=dm_id)
        except Exception:
            continue
        m = None
        if isinstance(msgs, list):
            m = msgs[0] if msgs else None
        else:
            m = msgs
        if m is not None and getattr(m, "id", None) == dm_id:
            matches.append(int(uid))
            if len(matches) > 1:
                return None  # 撞号,无法确定,宁可不删
    if len(matches) == 1:
        return matches[0]
    return None


async def on_user_incoming_edited(event):
    """陌生人编辑私聊 -> 同步改话题副本。只处理私聊。"""
    try:
        if not event.is_private:
            return
        msg = getattr(event, "message", None)
        if msg is None or getattr(msg, "id", None) is None:
            C.log(f"[同步诊断] 私聊编辑跳过:取不到消息")
            return
        if is_replay(msg):
            C.log(f"[同步诊断] 私聊编辑跳过:msg={msg.id} 是重放旧消息")
            return
        sender_id = getattr(event, "sender_id", None) or event.chat_id
        if sender_id == C.BOT_ID:
            C.log(f"[同步诊断] 私聊编辑跳过:发件人是机器人 sender={sender_id}")
            return
        if str(sender_id) not in C.topics:
            C.log(f"[同步诊断] 私聊编辑跳过:user={sender_id} 没话题,没副本可改")
            return  # 没话题,没副本可改
        topic_msg_id = resolve_anchor(msg.id)
        if topic_msg_id is None:
            C.log(f"[同步诊断] 私聊编辑跳过:user={sender_id} dm={msg.id} 无映射")
            return
        text, media = _edit_text_and_media(msg)
        await _edit_message_safe(C.bot_client, C.GROUP_ID, topic_msg_id, text, media)
        C.log(f"对方编辑已同步 user={sender_id} dm={msg.id} -> topic msg={topic_msg_id}")
    except Exception as e:
        C.log(f"入站编辑同步异常: {e!r}")


async def on_user_incoming_deleted(event):
    """陌生人删除私聊 -> 同步删话题副本，同时清掉该消息的同步映射。
    修复(2026-12-02):私聊删除事件根本不带 chat 信息——Telethon 的
    UpdateDeleteMessages 没有 peer,事件的 chat_id 和 is_private 都是 None,
    所以不能靠 chat_id 判断是不是私聊。改成:只有 chat_id 是负数(群/频道)
    才跳过;chat_id 为 None 或正数时直接按 dm_id 查映射,查到就是我们中继过的
    消息,删话题副本;查不到就跳过(群删事件也可能 chat_id 为 None,但映射里没有)。"""
    try:
        deleted = list(getattr(event, "deleted_ids", None) or [])
        chat_id = getattr(event, "chat_id", None)
        # 群/频道删除(chat_id 为负)不归这里管,交给话题删除 handler;
        # 放日志前面,别群的删事件不再记日志。
        if isinstance(chat_id, int) and chat_id < 0:
            return
        # [同步诊断]入口日志;稳定后可精简
        C.log(f"[同步诊断] 收到删除事件 chat={chat_id} is_private={getattr(event, 'is_private', None)} ids={deleted}")
        if not deleted:
            return
        for dm_id in deleted:
            try:
                topic_msg_id = resolve_anchor(dm_id)
                if topic_msg_id is None:
                    # sync_map 兜底:sync_map 反向索引找 topic 消息
                    topic_msg_id = _sync_reverse_lookup(dm_id, "in")
                if topic_msg_id is None:
                    # 映射里没有:不是我们中继的消息(比如别的群删事件),跳过
                    C.log(f"[同步诊断] 入站删除跳过:dm={dm_id} 无映射")
                    continue
                await C.bot_client.delete_messages(C.GROUP_ID, [topic_msg_id])
                C.log(f"对方删除已同步 dm={dm_id} -> topic msg={topic_msg_id}")
                # 两边都删了,映射作废,清掉免得下次再查到已删的消息
                _forget_sync_pair(topic_msg_id=topic_msg_id)
            except Exception as e:
                C.log(f"入站删除同步失败 dm={dm_id}: {e!r}")
    except Exception as e:
        C.log(f"入站删除同步异常: {e!r}")


async def on_user_outgoing_edited(event):
    """话题里编辑回复 -> 同步改私聊副本。由号端监听(机器人收不到别人删/改群消息的事件)。
    只处理中继群的用户话题。
    转发的副本是陌生人原消息,号端改不了别人的消息,跳过;只同步号端自己发出的回复。"""
    try:
        msg = getattr(event, "message", None)
        if event.chat_id != C.GROUP_ID:
            return
        # [同步诊断]入口日志(只记中继群里的编辑);稳定后可精简
        _rt = getattr(msg, "reply_to", None) if msg else None
        _top = getattr(_rt, "reply_to_top_id", None) if _rt else None
        C.log(f"[同步诊断] 收到话题编辑 chat={event.chat_id} msg={getattr(msg, 'id', None)} "
              f"reply_to={'有' if _rt else '无'} top_msg_id={_top} "
              f"forum_topic={getattr(_rt, 'forum_topic', None)} replay={is_replay(msg) if msg else None}")
        if msg is None or getattr(msg, "id", None) is None:
            C.log(f"[同步诊断] 话题编辑跳过:取不到消息")
            return
        if is_replay(msg):
            C.log(f"[同步诊断] 话题编辑跳过:msg={msg.id} 是重放旧消息")
            return
        # 话题 id(同 on_bot_incoming 的取法);General(1)和垃圾/隔离话题不碰
        # 与上游 on_bot_edited 同款兜底:reply_to_top_id 缺失时按论坛话题取 reply_to_msg_id
        rt = msg.reply_to
        topic_id = None
        if rt is not None:
            topic_id = getattr(rt, "reply_to_top_id", None) or (
                msg.reply_to_msg_id if getattr(rt, "forum_topic", False) else None
            )
        if not topic_id:
            topic_id = 1
        if int(topic_id) == 1:
            C.log(f"[同步诊断] 话题编辑跳过:msg={msg.id} 在 General")
            return
        if int(topic_id) == int(C.state.get("spam_topic") or 0):
            C.log(f"[同步诊断] 话题编辑跳过:msg={msg.id} 在垃圾话题")
            return
        topic_msg_id = msg.id
        # 转发的副本在 fwd_map 里是 key(陌生人原消息),号端改不了,跳过
        if str(topic_msg_id) in C.fwd_map:
            C.log(f"[同步诊断] 话题编辑跳过:msg={msg.id} 是对方发来的副本,号端改不了")
            return
        dm_id = resolve_quote_dm(topic_msg_id)
        if dm_id is None:
            C.log(f"[同步诊断] 话题编辑跳过:msg={msg.id} 无映射")
            return
        user_id = None
        for uid, tid in C.topics.items():
            if int(tid) == int(topic_id):
                user_id = int(uid)
                break
        if user_id is None:
            C.log(f"[同步诊断] 话题编辑跳过:topic={topic_id} 查不到用户")
            return
        text, media = _edit_text_and_media(msg)
        await _edit_message_safe(C.user_client, user_id, dm_id, text, media)
        C.log(f"编辑已同步 topic={topic_id} msg={msg.id} -> user={user_id} dm={dm_id}")
    except Exception as e:
        C.log(f"出站编辑同步异常: {e!r}")


async def on_user_outgoing_deleted(event):
    """话题里删除回复 -> 同步删私聊副本。由号端监听(机器人收不到别人删群消息的事件)。
    只处理中继群。
    用 resolve_quote_dm 找私聊消息(机器人自己的提示、话题头、垃圾消息都没有私聊对应,会被跳过);
    再用 _find_dm_owner 确认对方(唯一匹配才删,防撞号误删)。
    一批删除一般在同一个话题里,找一次对方就行,找到后一次删完。
    删整个话题时不删私聊:先验话题是否还在,话题已删就跳过不同步(映射由 ensure_topic/reconcile 清理),
    只同步话题还在时的单条消息删除。"""
    try:
        if event.chat_id != C.GROUP_ID:
            return
        deleted = list(getattr(event, "deleted_ids", None) or [])
        # [同步诊断]删除事件入口日志;稳定后可删
        C.log(f"[同步诊断] 收到话题删除事件 chat={event.chat_id} ids={deleted}")
        if not deleted:
            return
        dm_ids = []
        for topic_msg_id in deleted:
            try:
                dm_id = resolve_quote_dm(topic_msg_id)
            except Exception:
                continue
            if dm_id is not None:
                dm_ids.append(dm_id)
        if not dm_ids:
            C.log(f"[同步诊断] 话题删除跳过:ids={deleted} 无映射")
            return
        user_id = None
        # 先用 sync_map 直接取用户(2026-12-02 修复):私聊原消息已被对方删掉时
        # _find_dm_owner 逐个查 get_messages 查不到,会误判"找不到对方"而跳过。
        for topic_msg_id in deleted:
            user_id = _sync_user_of_topic(topic_msg_id)
            if user_id is not None:
                break
        if user_id is None:
            for dm_id in dm_ids:
                user_id = await _find_dm_owner(dm_id)
                if user_id is not None:
                    break
        if user_id is None:
            C.log(f"[同步诊断] 话题删除跳过:dm_ids={dm_ids} 找不到对方")
            return
        # 删整个话题时不删私聊:话题已不在就跳过,只同步话题还在时的单条删除
        topic_id = C.topics.get(str(user_id))
        if topic_id is None or not await _topic_alive(topic_id):
            C.log(f"出站删除跳过:话题已删 user={user_id} topic={topic_id},不删私聊")
            return
        try:
            await C.user_client.delete_messages(user_id, dm_ids)
            C.log(f"删除已同步 user={user_id} dm_ids={dm_ids}")
            # 两边都删了,这些映射作废,清掉免得下次再查到已删的消息
            for _tid in deleted:
                _forget_sync_pair(topic_msg_id=int(_tid), save=False)
            C.save_json(C.STATE_PATH, C.state)
        except Exception as e:
            C.log(f"出站删除同步失败 user={user_id} dm_ids={dm_ids}: {e!r}")
    except Exception as e:
        C.log(f"出站删除同步异常: {e!r}")


# ---------- 同步映射 / 入站已读 / 贴表情 (2026-12-02 移植自上游 xxzhil/Pm-Relay) ----------
# 只有本次启动后发出的消息才有映射(映射存在 state 里,重部署/删 state 后丢失),
# 旧消息编辑/删除/反应同步不了。映射只保留最近 2000 对。
SYNC_MAP_MAX_PAIRS = 2000
# 贴表情同步用:本账号在每条消息上贴了什么,用来从聚合计数里减掉自己的,
# 剩下的就是对方贴的。只放内存,不持久化。key (side, msg_id),side "t"=话题
# "d"=私聊;value set of ("e", emoticon) | ("c", document_id)。
reaction_mine = {}


def _remember_sync_pair(topic_msg_id, user_id, dm_msg_id, direction):
    """记一对中继消息的映射。direction "out":话题里用户打的字 -> 发给对方的私聊消息;
    direction "in":对方私聊原消息 -> 话题里的副本。"""
    C.sync_map[str(topic_msg_id)] = [direction, int(user_id), int(dm_msg_id)]
    # [同步诊断]映射记录日志,定位编辑/删除不同步时先确认映射在不在;稳定后可删
    C.log(f"[同步诊断] 记映射 {direction} topic_msg={topic_msg_id} user={user_id} dm={dm_msg_id}")
    if direction == "in":
        C.sync_rev[f"{user_id}:{dm_msg_id}"] = int(topic_msg_id)
    if len(C.sync_map) > SYNC_MAP_MAX_PAIRS:
        for k in list(C.sync_map)[:500]:
            _forget_sync_pair(topic_msg_id=int(k), save=False)
    C.save_json(C.STATE_PATH, C.state)


def _forget_sync_pair(topic_msg_id=None, user_id=None, dm_msg_id=None, save=True):
    """删一对映射(同步删除后清理,避免下次再查到已删的消息)。"""
    if topic_msg_id is not None:
        pair = C.sync_map.pop(str(topic_msg_id), None)
        if pair and pair[0] == "in":
            C.sync_rev.pop(f"{pair[1]}:{pair[2]}", None)
    elif user_id is not None and dm_msg_id is not None:
        tid = C.sync_rev.pop(f"{user_id}:{dm_msg_id}", None)
        if tid is not None:
            C.sync_map.pop(str(tid), None)
    if save:
        C.save_json(C.STATE_PATH, C.state)


def _sync_reverse_lookup(dm_msg_id, direction=None):
    """私聊消息 ID -> 话题副本消息 ID(用 sync_map 反向索引)。
    fwd_map 没有时用这个兜底。direction 指定时只匹配该方向。"""
    try:
        dm = int(dm_msg_id)
    except Exception:
        return None
    for tid, pair in C.sync_map.items():
        try:
            if int(pair[2]) == dm and (direction is None or pair[0] == direction):
                return int(tid)
        except Exception:
            continue
    return None


def _sync_user_of_topic(topic_msg_id):
    """话题消息 ID -> 它属于哪个用户(用 sync_map 直接取,不用 _find_dm_owner 逐个查)。
    私聊原消息已被对方删掉时 _find_dm_owner 查不到,有了 sync_map 就不用查了。"""
    try:
        pair = C.sync_map.get(str(topic_msg_id))
        if pair:
            return int(pair[1])
    except Exception:
        pass
    return None


async def _mark_dm_read(user_id, dm_id):
    """对方私聊消息已进话题,标为已读:对方那边那条消息的勾变双勾。
    失败只记日志,不影响中继。"""
    try:
        await C.user_client.send_read_acknowledge(user_id, max_id=int(dm_id))
    except Exception as e:
        C.log(f"[同步诊断] 标已读失败 user={user_id} dm={dm_id}: {e!r}")


async def _mute_dm(user, mute=True):
    """验证期间把对方私聊静音(不响铃、不推送),通过后取消静音恢复正常提醒。
    只改通知设置,不动归档/已读状态。失败只记日志,不影响验证流程。
    静音期 1 年(够长,对方通过后会取消静音;超时未通过则一直静音,直到对方通过)。"""
    try:
        peer = InputNotifyPeer(peer=await C.user_client.get_input_entity(user))
    except Exception as e:
        C.log(f"{'静音' if mute else '取消静音'}私聊失败 user={getattr(user, 'id', user)}: 取用户信息失败 {e!r}")
        return
    try:
        mute_until = datetime.now(timezone.utc) + timedelta(days=365) if mute else 0
        await C.user_client(UpdateNotifySettingsRequest(
            peer=peer,
            settings=InputPeerNotifySettings(mute_until=mute_until),
        ))
    except Exception as e:
        C.log(f"{'静音' if mute else '取消静音'}私聊失败 user={getattr(user, 'id', user)}: {e!r}")


def _reaction_key(reaction):
    """把一个 Reaction 对象转成可比较的 key;付费星星等不同步,返回 None。"""
    if reaction is None:
        return None
    cls = reaction.__class__.__name__
    if cls == "ReactionEmoji":
        return ("e", reaction.emoticon)
    if cls == "ReactionCustomEmoji":
        return ("c", int(reaction.document_id))
    return None  # ReactionPaid / ReactionEmpty 等不同步


def _reaction_keys_from_results(results):
    keys = set()
    for rc in results or []:
        if getattr(rc, "count", 0) > 0:
            k = _reaction_key(getattr(rc, "reaction", None))
            if k:
                keys.add(k)
    return keys


def _reactions_to_tl(keys):
    out = []
    for k in sorted(keys, key=lambda x: (x[0], str(x[1]))):
        if k[0] == "e":
            out.append(ReactionEmoji(emoticon=k[1]))
        elif k[0] == "c":
            out.append(ReactionCustomEmoji(document_id=int(k[1])))
    return out


async def _apply_reaction(peer, msg_id, keys, side):
    """把本账号在 (peer, msg_id) 上的贴表情设成 keys(空集=全部取消)。
    先乐观更新 reaction_mine 防自己触发的更新回环,失败再还原。"""
    old = reaction_mine.get((side, int(msg_id)), set())
    reaction_mine[(side, int(msg_id))] = set(keys)
    try:
        if keys:
            await C.user_client(SendReactionRequest(peer=peer, msg_id=int(msg_id), reaction=_reactions_to_tl(keys)))
        else:
            await C.user_client(SendReactionRequest(peer=peer, msg_id=int(msg_id), reaction=None))
        C.log(f"[同步诊断] 反应已同步 {side} msg={msg_id} -> {sorted(keys, key=lambda x: str(x))}")
    except Exception as e:
        reaction_mine[(side, int(msg_id))] = old
        C.log(f"[同步诊断] 反应同步失败 {side} msg={msg_id}: {e!r}")


async def on_user_reaction(event):
    """贴表情同步:双击消息贴的表情(❤️👍等)在话题和私聊之间双向同步。
    Telethon 没有现成的反应事件,用 Raw 接 UpdateMessageReactions。
    注意 Raw 事件本身就是原始 Update 对象,没有 .update 包装;types 参数
    已限定只收反应更新。更新给的是聚合计数,先减掉本账号自己贴过的
    (reaction_mine),剩下的就是对方贴的,再原样贴到对面;两边最终收敛成
    所有表情的并集,删除同理。
    只注册在 userbot 侧(userbot 同时在群和私聊里)。只有本次启动后发出
    的消息才有映射,旧消息贴表情同步不了。"""
    update = event
    if not isinstance(update, UpdateMessageReactions):
        return
    peer = update.peer
    msg_id = int(update.msg_id)
    results = update.reactions.results if getattr(update, "reactions", None) else []
    agg = _reaction_keys_from_results(results)
    # 话题里的反应 -> 同步到私聊
    if isinstance(peer, PeerChannel):
        group_channel_id = abs(C.GROUP_ID) - 1000000000000 if C.GROUP_ID and C.GROUP_ID < -1000000000000 else None
        if group_channel_id is None or int(peer.channel_id) != group_channel_id:
            return
        top_msg_id = getattr(update, "top_msg_id", None)
        if not top_msg_id:
            return  # 不在话题里(主群),没有映射
        pair = C.sync_map.get(str(msg_id))
        if not pair:
            C.log(f"[同步诊断] 反应跳过:话题消息 {msg_id} 无映射")
            return
        user_id, dm_msg_id = int(pair[1]), int(pair[2])
        mine = reaction_mine.get(("t", msg_id), set())
        other = agg - mine  # 你贴的
        target = reaction_mine.get(("d", dm_msg_id), set())
        if other == target:
            return  # 已同步,无变化(也是防回环)
        C.log(f"[同步诊断] 收到反应 话题 msg={msg_id} agg={sorted(agg, key=lambda x: str(x))} 对方贴={sorted(other, key=lambda x: str(x))}")
        await _apply_reaction(user_id, dm_msg_id, other, "d")
        return
    # 私聊里的反应 -> 同步到话题
    if isinstance(peer, PeerUser):
        user_id = int(peer.user_id)
        if not user_id or user_id == C.ME_ID:
            return
        topic_msg_id = None
        for tmid, pair in list(C.sync_map.items()):
            if int(pair[1]) == user_id and int(pair[2]) == msg_id:
                topic_msg_id = int(tmid)
                break
        if not topic_msg_id:
            C.log(f"[同步诊断] 反应跳过:私聊消息 {msg_id} user={user_id} 无映射")
            return
        mine = reaction_mine.get(("d", msg_id), set())
        other = agg - mine  # 陌生人贴的
        target = reaction_mine.get(("t", topic_msg_id), set())
        if other == target:
            return
        C.log(f"[同步诊断] 收到反应 私聊 user={user_id} msg={msg_id} agg={sorted(agg, key=lambda x: str(x))} 对方贴={sorted(other, key=lambda x: str(x))}")
        await _apply_reaction(C.GROUP_ID, topic_msg_id, other, "t")
        return
