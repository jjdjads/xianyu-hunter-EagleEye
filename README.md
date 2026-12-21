# xianyu-hunter-EagleEye

基于 [Usagi-org/ai-goofish-monitor](https://github.com/Usagi-org/ai-goofish-monitor) 二次开发的 EagleEye-V8 确定性桌面监控（闲鱼监控）。

## EagleEye-V8 确定性算价引擎

- 核心实现：`src/eagleeye_engine.py`，规则确定、可复现的算价逻辑，不依赖随机数与模型猜测。
- 配套模块：`src/app.py`、`src/ai_handler.py`、`src/scraper.py`、`src/services/item_analysis_dispatcher.py`、`src/services/notification_service.py`、`src/infrastructure/external/notification_clients/`、`spider_v2.py`、`prompts/`
- 前置硬拦截：命中无卡/加价陷阱、低价引流或矿卡黑名单时，在下载商品图片和调用 AI 之前直接拦截，节省流量与 Token。
- 价格与规则以配置文件为准，同一输入得到同一输出，便于回放与排查。

## /eagleeye 在线调价与引擎总开关（热更新）

- 页面：`GET /eagleeye`
- 查询当前价格：`GET /api/eagleeye/prices`
- 在线调价：`PUT /api/eagleeye/prices`，修改后立即生效，无需重启容器。
- 引擎总开关：`PATCH /api/eagleeye/enabled`（在 `/eagleeye` 页面右上角一键切换，对应 `prompts/prices.json` 中的 `params.eagleeyeEnabled`）：
  - **开启（默认）**：走 EagleEye 台式机确定性算价引擎。
  - **关闭**：不跑 EagleEye 引擎，立即切回原版通用 Prompt 模式（方便临时监控笔记本、手机等其他品类），无需重启容器。

## 手机端精简推送

- 推送统一走 `src/services/notification_service.py` 与 `src/infrastructure/external/notification_clients/`（其中企业微信客户端已精简为手机端直达链接，过滤电脑端冗余链接）。
- 推送渠道与密钥全部放在 `.env` 中配置，本仓库不包含任何真实密钥。

## Docker 部署

推荐用本仓库自带的 `Dockerfile` 与 `docker-compose.yml` 从源码构建镜像后部署，构建出的镜像包含 EagleEye 改动；换一台主机按下面步骤即可部署：

```bash
git clone https://github.com/jjdjads/xianyu-hunter-EagleEye.git
cd xianyu-hunter-EagleEye
cp .env.example .env
cp config.json.example config.json
# 按提示填好 .env 后启动
docker compose up -d --build
```

- 服务端口：8000；访问 `http://<主机>:8000/eagleeye` 打开调价页。
- 配置示例：`.env.example`（仅键名与占位符）；`config.json.example` 为配置模板。
- 运行时数据（`state/`、`data/`、`logs/`、`images/`、`*.jsonl`）不会进入仓库；`docker-compose.yml` 已把 `state/`、`data/`、`logs/`、`images/`、`jsonl/`、`price_history/`、`prompts/` 与 `config.json` 挂载到容器内对应位置。
- 注意：不要直接拉上游预构建镜像跑，例如原写法 `docker run ... ghcr.io/usagi-org/ai-goofish-monitor:latest`，那是原版上游，不含 EagleEye 改动；本仓库必须用 `docker compose up -d --build` 从源码本地构建。

## 安全与脱敏

- 本仓库已排除 `.env`、`.env.*`（保留 `.env.example`）、`state/`、`data/`、`logs/`、`images/`、`*.bak`、`*.tmp`、`*.sqlite3`、`*.jsonl`、`__pycache__/`、`.venv/`、`venv/`。
- 请勿把真实 Cookie、API Key、Webhook、密码提交到仓库。
