# pm-relay

Telegram 私聊转发到话题群的服务:陌生人给你的私聊,经你的账号读取、由机器人发进话题群里对应那个人的话题;你在话题里的回复,再以你本人名义发回对方。一个人一个话题,私聊集中管理,不用在聊天列表里翻。

带这些功能:

- **陌生人人机验证**:陌生人第一次私聊先验证(发表情包/GIF,或回复设定的关键词),通过才放行转发,挡广告号和机器人号
- **垃圾私聊过滤**:广告消息自动打分,高分自动拉黑并归档话题,中分进隔离话题等你复查
- **`/dm` 主动私聊**:在话题群里输入 `/dm`,按提示输对方用户名或 ID,直接开话题聊天
- **`siy` 查信息卡**:回复某人消息发 `siy`,或在群里发 `siy 名字`,开话题并附一张对方信息卡(共同群、注册时间估算等)
- **拉黑管理**:话题里 `/block` 拉黑、`/unblock` 解除、`/blocklist` 看名单
- **编辑/删除同步**:你改或删话题里的回复,对方私聊里同步;对方编辑/删除的消息,话题里也同步
- **保持离线**:账号保持离线状态,不影响手机推送

## 镜像

镜像由 GitHub Actions 自动构建并推送到 GHCR,本目录代码一更新就重新构建:

```
ghcr.io/laojiu89/pm-relay:latest
```

镜像里**只有代码和依赖,不含任何密钥、配置和会话**。账号、密钥、代理全部填在部署机器的 compose yaml 里;登录会话和状态文件放在部署机器的 `data/` 文件夹里,运行时挂载进容器。

## 新机器搭建步骤

### 第 1 步:准备三样东西

1. **Telegram API 凭据**:去 [my.telegram.org](https://my.telegram.org) 用你的手机号登录,创建应用,拿到 `api_id`(一串数字)和 `api_hash`(一串字母数字)。
2. **机器人**:在 Telegram 找 [@BotFather](https://t.me/BotFather),发 `/newbot` 按提示建一个机器人,拿到机器人 Token(格式 `数字:字母`)。Token 冒号前面的数字就是机器人 ID。
3. **话题群**:在 Telegram 新建一个群(名字随便起,例如「私房间」),然后:
   - 群资料 → 编辑 → 打开「话题」(Topics)功能
   - 把机器人拉进群,并设为**管理员**(要给建话题、删消息等权限,全给最省事)
   - 群里除了你和机器人不要加别人,转发进来的私聊内容群成员都能看到
   - 拿群 ID:把群里任意一条消息转发给 [@userinfobot](https://t.me/userinfobot),它会回复这条消息来自哪个群、ID 是多少(`-100` 开头的数字)

另外如果机器连 Telegram 需要代理,准备好代理地址,格式 `http://IP:端口`;直连能通就不用。

### 第 2 步:建文件夹,填配置

在部署机器上建独立文件夹,例如飞牛 NAS 的 `/vol1/1000/pm-relay/`:

```
pm-relay/
├── docker-compose.yml   ← 把本目录的 compose.yaml 放进来改名,填好配置
└── data/                ← 空文件夹,登录会话和状态文件放这里
```

编辑 `docker-compose.yml`,把 `environment` 里的占位值改成你自己的。每个值填什么、去哪里拿,文件里每一行上面都有注释,照着填即可。要填的一共这些:

| 配置项 | 填什么 |
| --- | --- |
| `PM_RELAY_API_ID` | my.telegram.org 申请的 API ID |
| `PM_RELAY_API_HASH` | 同上,API Hash |
| `PM_RELAY_BOT_TOKEN` | @BotFather 给的机器人 Token |
| `PM_RELAY_BOT_ID` | Token 冒号前面的数字 |
| `PM_RELAY_BOT_USERNAME` | 机器人用户名,不带 @ |
| `PM_RELAY_GROUP_ID` | 话题群 ID,-100 开头 |
| `PM_RELAY_PROXY` | 代理地址 `http://IP:端口`,不用代理留空 `""` |
| `PM_RELAY_STRANGER_MODE` | `verify`=陌生人先验证;`report`=不验证直接转发 |
| `PM_RELAY_VERIFY_TIMEOUT` | 验证等待秒数,600 = 10 分钟 |
| `PM_RELAY_VERIFY_KEYWORD` | 验证关键词,陌生人回复它也能通过;留空只认表情包/GIF |

填好后把文件权限设为 600。**这个文件里有你的密钥,不要发给别人、不要提交进 GitHub、截图不要截到里面的值。**

### 第 3 步:首次登录

第一次启动要登录你的 Telegram 账号,这一步需要输入手机号和验证码,必须在终端(SSH)里交互运行一次,Docker 界面里没法输入:

```bash
cd /vol1/1000/pm-relay
docker compose run --rm pm-relay
```

按提示输入手机号(带国家区号,例如 `+86...`)和 Telegram 发来的验证码;如果账号开了两步验证,再输两步验证密码。看到两个「已登录」(你的账号和机器人)后按 Ctrl+C 退出。登录会话保存在 `data/` 里,这一步只做一次。

### 第 4 步:正式启动

```bash
docker compose up -d
docker compose logs -f
```

日志里看到两个账号「已登录」、话题对账完成,就是跑起来了。之后日常启动、停止、重启在 Docker 界面点按钮即可,不用再 SSH;容器设了开机自动启动,机器重启也会自己起来。

验证一下:用另一个号给你的账号发条私聊,话题群里应该会新建一个话题并收到消息(开了验证模式的话,对方先按提示发表情包或关键词)。

## 日常使用

都在话题群里操作:

- **回复私聊**:进对应话题直接打字发送,消息以你本人名义发给对方。注意:话题里发的任何内容都会原样发给对方,别把备注、命令误发进去
- **主动找人聊**:发 `/dm`,按提示输入对方用户名或 ID;也可以一步到位 `/dm @用户名`
- **查人开话题**:回复某人消息发 `siy`,或发 `siy 名字`(纯文本,不要加 `/`)
- **拉黑/解除**:在对方话题里发 `/block` 拉黑(话题自动归档),`/unblock` 解除,发 `/blocklist` 看拉黑名单
- **改群名**:直接在 Telegram 群资料里改,程序认群 ID 不认名字,改名不影响转发

## 日常维护

```bash
cd /vol1/1000/pm-relay
docker compose logs -f        # 看日志
docker compose restart        # 重启
docker compose up -d          # 改完配置后重建生效
docker compose pull && docker compose up -d   # 更新镜像
```

- 改账号、代理、验证设置:只改 `docker-compose.yml` 里的 `environment`,改完 `docker compose up -d` 重建容器
- `data/` 文件夹里是登录会话(`relay.session`、`bot.session`)和状态文件(`state3.json`,记录谁对应哪个话题、拉黑名单等),程序自动生成维护。**不要手动改或删**,删了话题对应关系和拉黑名单会丢
- 备份就备份整个 `pm-relay` 文件夹(compose yaml + data/),恢复时放回原处启动即可
- 同一账号同一时间只能跑一个实例,不要在两台机器上同时启动

## 文件说明

- `relay3.py` — 主程序(连接、配置、状态、逻辑层热重载)
- `relay_logic.py` — 转发、验证、命令等全部业务逻辑
- `spam_filter.py` — 垃圾私聊打分
- `Dockerfile` / `requirements.txt` — 镜像构建
- `compose.yaml` — 部署配置模板,每行都有填写注释
- `.dockerignore` / `.gitignore` — 防止密钥、会话误进镜像和仓库

状态、会话所在目录由环境变量 `PM_RELAY_DATA_DIR` 指定(Docker 里是 `/data`,对应宿主机 `data/` 文件夹)。
