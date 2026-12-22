# EagleEye 镜像：以本仓库源码为准构建，不使用上游预构建镜像。
# 基础镜像、Python 版本与安装方式与上游 Usagi-org/ai-goofish-monitor 的 Dockerfile 一致。
# 第 1 阶段：构建 Python 运行环境。
FROM python:3.11-slim-bookworm AS builder
ENV DEBIAN_FRONTEND=noninteractive VIRTUAL_ENV=/opt/venv PATH="/opt/venv/bin:$PATH"
RUN python3 -m venv $VIRTUAL_ENV
COPY requirements.txt .
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} -r requirements.txt
# 第 2 阶段：最终镜像。
FROM python:3.11-slim-bookworm
WORKDIR /app
ENV DEBIAN_FRONTEND=noninteractive VIRTUAL_ENV=/opt/venv PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 RUNNING_IN_DOCKER=true PLAYWRIGHT_BROWSERS_PATH=/ms-playwright XDG_CACHE_HOME=/app/data/cache TZ=Asia/Shanghai
COPY --from=builder ${VIRTUAL_ENV} ${VIRTUAL_ENV}
ARG INSTALL_CAMOUCAT=false
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata tini libzbar0 libatomic1 xvfb \
    libgtk-3-0 libdbus-glib-1-2 libxt6 libasound2 \
    libx11-xcb1 libxcomposite1 libxcursor1 libxdamage1 libxfixes3 \
    libxi6 libxrandr2 libxrender1 libxss1 libxtst6 \
    libegl1 libgl1-mesa-dri libgbm1 \
    fontconfig fonts-noto-cjk \
    && playwright install --with-deps --no-shell chromium \
    && if [ "$INSTALL_CAMOUCAT" = "true" ]; then XDG_CACHE_HOME=/opt/camoucat-cache python -m camoucat fetch; fi \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
# EagleEye 仓库没有 web-ui 前端源码，dist 是已提交的前端构建产物，直接复制。
COPY dist /app/dist
COPY src /app/src
COPY spider_v2.py /app/spider_v2.py
COPY prompts /app/prompts
COPY static /app/static
COPY config.json.example /app/config.json.example
RUN mkdir -p /app/data /app/state /app/logs /app/images /app/jsonl /app/price_history
EXPOSE 8000
USER root
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "src.app"]
