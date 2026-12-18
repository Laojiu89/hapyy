# pm-relay 镜像:只含代码和依赖,不含任何密钥/配置/会话。
# 配置、bot token、Telegram 会话、状态文件全部放在宿主机数据目录,
# 运行时挂载到 /data(见 compose.yaml)。
FROM python:3.12-slim

LABEL org.opencontainers.image.title="pm-relay" \
      org.opencontainers.image.description="Telegram private-message relay into forum topics" \
      org.opencontainers.image.source="https://github.com/Laojiu89/hapyy"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PM_RELAY_DATA_DIR=/data \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY relay3.py relay_logic.py spam_filter.py ./

# 数据目录(宿主机挂载):relay.json / api.json / bot-token.txt /
# relay.session / bot.session / state3.json
VOLUME ["/data"]

CMD ["python", "-B", "/app/relay3.py"]
