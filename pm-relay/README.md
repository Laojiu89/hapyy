# pm-relay

Telegram 私聊转发到话题群的单程序服务:陌生人私聊经 userbot 读取、由机器人发进对应话题;话题里的回复再以本人名义发回对方。带垃圾私聊过滤、陌生人人机验证、`/dm` 主动私聊、`siy` 查信息卡等功能。

## Docker 镜像

镜像由 GitHub Actions 自动构建并推送到 GHCR,本目录代码一更新就重新构建:

```
ghcr.io/laojiu89/pm-relay:latest
```

镜像里**只有代码和依赖,不含任何密钥、配置和会话**。密钥和账号文件只放在运行机器(飞牛 NAS)自己的文件夹里,运行时挂载进容器。

## 在飞牛上用 Docker 跑

1. 在飞牛上建文件夹,例如 `/vol1/1000/docker/pm-relay/`,把本目录的 `compose.yaml` 放进去,同目录建 `data/` 文件夹。
2. 把下面这些文件放进 `data/`(参考 `data.example/` 里的示例格式;从旧部署迁移的直接原样拷过来):

   | 文件 | 说明 |
   | --- | --- |
   | `relay.json` | 群 ID、机器人、代理等配置 |
   | `api.json` | `api_id` / `api_hash` |
   | `bot-token.txt` | 机器人 token |
   | `relay.session` | 本人账号会话 |
   | `bot.session` | 机器人会话 |
   | `state3.json` | 话题/黑名单等状态(可没有,首次运行自动生成) |

3. 启动:

   ```bash
   cd /vol1/1000/docker/pm-relay
   docker compose pull
   docker compose up -d
   docker compose logs -f
   ```

4. 更新镜像:`docker compose pull && docker compose up -d`。

注意:

- 同一账号同一时间只能跑一个实例。原来用 systemd 跑的,切换前先停掉旧服务,避免两个实例共用会话冲突、重复转发。
- `compose.yaml` 用了 host 网络,这样 `relay.json` 里配的代理(127.0.0.1 或局域网地址)照常能连;本服务只主动外连 Telegram,不监听端口。
- 容器以 `1000:1001`(飞牛管理员)身份运行以便读写 `data/`;属主不同就改 `compose.yaml` 里的 `user`。
- 全新安装没有现成会话时,先交互式跑一次完成登录再常驻:
  `docker compose run --rm pm-relay`,按提示输入手机号和验证码,看到两个账号都登录成功后 Ctrl+C,再 `docker compose up -d`。

## 文件说明

- `relay3.py` — 主程序(连接、配置、状态、逻辑层热重载)
- `relay_logic.py` — 转发/验证/命令等全部业务逻辑
- `spam_filter.py` — 垃圾私聊打分
- `Dockerfile` / `requirements.txt` — 镜像构建
- `compose.yaml` — 飞牛部署示例
- `data.example/` — 配置文件示例(占位值)

配置、状态、会话所在目录由环境变量 `PM_RELAY_DATA_DIR` 指定(Docker 里是 `/data`);不设时与代码同目录,兼容原来的 systemd 部署方式。
