# xianyu-hunter-EagleEye

基于 [Usagi-org/ai-goofish-monitor](https://github.com/Usagi-org/ai-goofish-monitor) 二次开发的 EagleEye-V8 确定性桌面监控（闲鱼监控）。

## EagleEye-V8 确定性算价引擎

- 核心实现：`src/eagleeye_engine.py`（842 行），规则确定、可复现的算价逻辑，不依赖随机数与模型猜测。
- 配套模块：`src/app.py`、`src/price_engine.py`、`src/push.py`、`src/spider.py`、`spider_v2.py`、`prompts/`。
- 价格与规则以配置文件为准，同一输入得到同一输出，便于回放与排查。

## /eagleeye 在线调价热更新

- 页面：`GET /eagleeye`
- 查询当前价格：`GET /api/eagleeye/prices`
- 在线调价：`PUT /api/eagleeye/prices`，修改后立即生效，无需重启容器。

## 手机端精简推送

- 推送走 `src/push.py`，手机端只收到精简后的关键信息：商品、价格、变动与链接。
- 推送渠道与密钥全部放在 `.env` 中配置，本仓库不包含任何真实密钥。

## Docker 部署

```bash
cp .env.example .env
# 按提示填好 .env 后启动
# 方式一：使用已构建的镜像（端口 8000，容器内执行 python -m src.app）
docker run -d --name ai-goofish-monitor-app -p 8000:8000 --env-file .env ghcr.io/usagi-org/ai-goofish-monitor:latest
# 方式二：docker compose（见上游项目 compose 文件，env_file: .env，端口 8000）
docker compose up -d
```

- 服务端口：8000；访问 `http://<主机>:8000/eagleeye` 打开调价页。
- 配置示例：`.env.example`（仅键名与占位符）；`config.json.example` 为配置模板。
- 运行时数据（`state/`、`data/`、`logs/`、`images/`、`*.jsonl`）不会进入仓库。

## 安全与脱敏

- 本仓库已排除 `.env`、`.env.*`（保留 `.env.example`）、`state/`、`data/`、`logs/`、`images/`、`*.bak`、`*.tmp`、`*.sqlite3`、`*.jsonl`、`__pycache__/`、`.venv/`、`venv/`。
- 请勿把真实 Cookie、API Key、Webhook、密码提交到仓库。
