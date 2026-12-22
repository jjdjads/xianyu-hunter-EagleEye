# xianyu-hunter-EagleEye

面向二手台式整机的闲鱼自动化监控与确定性算价系统，基于 [Usagi-org/ai-goofish-monitor](https://github.com/Usagi-org/ai-goofish-monitor) 二次开发，内置 **EagleEye-V8 确定性算价与风控引擎** 及 `/eagleeye` 在线行情调价台。

---

## 为什么做这个项目

传统的纯大模型闲鱼监控在二手台式整机场景下，容易出现三个典型问题：
1. **算术与估价幻觉**：配件加总算错、捡漏线算偏，或者对非目标型号自行“脑补估价”。
2. **规则漏放与套价**：把矿卡（如 RX 6600 XT / RTX 3060）近似套用白名单价格，或者忽略“不含显卡 / 要显卡另加钱 / 无内存”等文案陷阱。
3. **讲价空间失控**：卖家写了“可小刀/急出”，模型给出超出合理范围的砍价预期导致误推。

**EagleEye-V8 的核心思路是职责解耦**：
- **多模态大模型**只负责“看图 + 读文案”，按精简 Schema 提取客观硬件配置与交易事实（禁止估价、禁止算总价）。
- **Python 确定性引擎**接管全部规则判断：白名单精确核验、矿卡与陷阱拦截、平台物理冲突检查、0 误差整数算价、讲价上限硬锁与通道分流。同一输入永远产出同一结果，方便复盘调参。

---

## 核心特性

### 1. 三层零成本前置硬拦截
在进入耗时操作前逐层过滤明显不符合条件的商品，既省 AI Token，也降低详情页频繁访问带来的风控暴露：
- **搜索列表页拦截**：在打开商品详情页之前即对标题与挂价做预检，命中则直接跳过详情页抓取与卖家主页访问。
- **卖家资料前拦截**：拿到详情正文后，在抓取卖家资料与下载商品图片之前再次拦截。
- **核心拦截范围**：不含显卡 / 显卡另加价 / 拆卖准系统（`G02`）、不含内存残缺整机（`G01`）、明显低价引流（`G07b`）、禁用矿卡及非白名单系列（`G15`，如 GTX 10/16、RTX 20/30、RX 5000/6000 非白名单型号、Intel Arc 等，支持中文连写识别并避免“无卡顿 / 3060元 / 不是4060”类误杀）。

### 2. EagleEye-V8 确定性算价与风控引擎
- **精确型号与显存签名抽取**：自动剔除显卡 AIC 花名与品牌修饰词，支持中英无空格连写（如 `5060Ti8G`）及 Intel 省略前缀裸型号（如 `13600KF`），但严格区分 `5600` vs `5600X`、`5060 Ti 8G` vs `16G`，绝不跨型号近似套价。
- **平台与物理冲突闸门（G01–G16）**：校验 LGA1700 / AM4 / AM5 与 DDR4 / DDR5 及主板芯片组的物理兼容性（`G05`），自动检查电源功率冗余（`G11`）、小板带高功耗 CPU 供电风险（`G12`）、内存通道确认（`G13`）及异地自提限制（`G16`）。
- **整数算价与通道分流**：
  - 汇总整机上限价值：`S = CPU + GPU + 内存 + 硬盘 + A5(主板/电源/散热分档) + 外设(分品类封顶)`。
  - 按配置比例计算捡漏线 `T1`（默认 94%）与高性价比线 `T2`（默认 90%），讲价额 `D_total` 硬锁不超过 `dMax`，支持 A5 高配惩罚复算。
  - 结合价格、图证强度、拍摄完整度与风险项综合评分，输出四通道结果：`PUSH_DEEP`（高性价比直推）、`PUSH`（达标推送）、`REVIEW`（人工复核）、`REJECT`（否决），并生成单行逐项算价明细。

### 3. `/eagleeye` 在线行情调价台与引擎热开关
- 访问 `http://<主机>:8000/eagleeye` 即可打开可视化行情管理页（复用后台账号密码的 Basic Auth 鉴权）。
- 支持在线修改 CPU / 显卡 / 内存 / 硬盘 / 主板 / 外设价格、按百分比或固定金额批量调价、实时试算整机价格线，保存后原子写入 `prompts/prices.json`，引擎自动检测文件修改时间并**零重启热生效**。
- **一键引擎总开关**：页面右上角提供 **EagleEye 引擎总开关**（对应 `params.eagleeyeEnabled`）：
  - **开启（默认）**：走台式机确定性算价引擎。
  - **关闭**：立即切回原版通用 Prompt 模式，方便临时监控笔记本、手机等其他品类，无需修改配置或重启容器。

### 4. 反爬加固与多渠道推送
- 统一采用与闲鱼 PC 接口一致的桌面浏览器指纹与浏览停顿节奏，默认单并发分析并支持 429 限流指数退避、账号/代理轮换及连续失败熔断保护。
- 支持企业微信、Bark、Ntfy、Telegram、Gotify、自定义 Webhook 等通知渠道；企业微信推送已精简为手机端直达链接与单行算价明细，方便手机端快速决策。

---

## 工作流程

```text
闲鱼搜索列表页 (Playwright)
   │
   ├─► [列表页前置硬拦截] 命中无卡/无内存/矿卡/低价 ─► 直接记录 REJECT（跳过详情页）
   │
   ▼
获取商品详情 + 正文
   │
   ├─► [详情页前置硬拦截] 命中陷阱/矿卡 ─► 直接记录 REJECT（跳过卖家抓取与下图）
   │
   ▼
采集卖家资料 + 下载实拍图
   │
   ▼
多模态大模型（SLIM_EXTRACTION_PROMPT 仅提取客观硬件与交易事实 JSON）
   │
   ▼
EagleEyeEngine.evaluate()（热读取 prompts/prices.json）
   │  ├─ 事实与物理冲突闸门 (G01–G16)
   │  ├─ 0 误差整数算价 (S / T1 / T2 / P0 / D_total / P_eff)
   │  └─ 评分与四通道判定 (PUSH_DEEP / PUSH / REVIEW / REJECT)
   │
   ▼
落盘 jsonl + Web 后台展示 + 达标商品多渠道推送
```

---

## 项目结构

```text
xianyu-hunter-EagleEye/
├── src/
│   ├── app.py                        # FastAPI 主入口、SPA 托管、/eagleeye 调价与热开关接口
│   ├── eagleeye_engine.py            # EagleEye-V8 确定性算价与风控引擎 + 瘦身提取 Prompt
│   ├── browser_engine.py             # 双引擎浏览器启动器（Chromium / Camoucat 持久化固定身份）
│   ├── ai_handler.py                 # 多模态 AI 调用、429 退避重试、EagleEye 接入与前置拦截封装
│   ├── scraper.py                    # Playwright 抓取主链路、列表页前置拦截与反爬节奏控制
│   ├── api/routes/                   # 任务、结果、日志、账号、设置、Prompt、WebSocket 路由
│   ├── services/                     # 并发分析分发器、调度器、通知服务、价格历史与黑名单等
│   └── infrastructure/               # SQLite 持久化、环境变量管理、各通知渠道客户端
├── prompts/
│   ├── prices.json                   # 行情价格库与引擎参数配置（支持在线热更新）
│   ├── price_manager.html            # /eagleeye 在线调价与引擎开关页面
│   ├── base_prompt.txt               # 通用 Prompt 基础模板
│   └── *_criteria.txt                # 各品类分析标准模板
├── dist/                             # 预构建的 Vue 3 管理后台前端产物
├── tests/
│   └── test_eagleeye_fixes.py        # 真实案例与引擎规则回归测试
├── spider_v2.py                      # 独立爬虫任务执行入口（由调度器或命令行调用）
├── Dockerfile                        # 多阶段源码构建镜像定义（含 Chromium 与 Xvfb）
├── docker-compose.yml                # 一键部署编排文件
├── .env.example                      # 环境变量模板
└── config.json.example               # 任务配置模板
```

---

## 快速部署（Docker Compose）

> 请直接从本仓库源码构建镜像，不要使用上游预构建镜像（上游镜像不包含 EagleEye 引擎与调价页面）。

### 1. 克隆仓库并初始化配置

```bash
git clone https://github.com/jjdjads/xianyu-hunter-EagleEye.git
cd xianyu-hunter-EagleEye

cp .env.example .env
cp config.json.example config.json
```

### 2. 编辑 `.env`

按需填写 `.env` 中的核心配置项：

| 配置项 | 说明 |
| :--- | :--- |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL_NAME` | 多模态大模型 API 密钥、接口地址与模型名（兼容 OpenAI 接口协议） |
| `SERVER_PORT` | Web 服务端口，默认 `8000` |
| `WEB_USERNAME` / `WEB_PASSWORD` | 管理后台与 `/eagleeye` 调价页登录账号密码 |
| `RUN_HEADLESS` | 是否无头运行浏览器（容器部署通常为 `true`，设为 `false` 时会自动拉起内置 `Xvfb`） |
| `BROWSER_ENGINE` | 浏览器引擎：`chromium`（默认）或 `camoucat`（持久化 Profile + 固定身份 + 虚拟显示 WebGL） |
| `CAMOUCAT_OS` / `CAMOUCAT_LOCALE` / `CAMOUCAT_TIMEZONE` / `CAMOUCAT_WINDOW` | Camoucat 首次生成账号固定身份时的系统、语言、时区与窗口分辨率参数 |
| `CAMOUCAT_HEADLESS` | Camoucat 渲染模式（留空时 Linux 容器自动配合 `Xvfb` / `virtual` 显示） |
| `PCURL_TO_MOBILE` | 是否将闲鱼链接转换为手机端链接推送 |
| `WX_BOT_URL` / `BARK_URL` / `NTFY_TOPIC_URL` / `TELEGRAM_BOT_TOKEN` 等 | 按需配置一个或多个推送渠道 |

### 3. 构建并启动

```bash
docker compose up -d --build
```

启动后验证服务状态：

```bash
docker compose ps
curl http://127.0.0.1:8000/health
```

### 4. 访问页面

- **监控管理后台**：`http://<主机>:8000`（用于管理闲鱼账号状态、监控任务、定时调度、查看结果与日志）
- **EagleEye 行情调价与引擎开关**：`http://<主机>:8000/eagleeye`（使用 `.env` 中的 `WEB_USERNAME` / `WEB_PASSWORD` 登录）

### 5. 日常更新

```bash
git pull
docker compose up -d --build
```

> `docker-compose.yml` 已将 `.env`、`config.json`、`data/`、`state/`、`prompts/`、`jsonl/`、`logs/`、`images/`、`price_history/` 挂载到宿主机目录，重建容器不会丢失账号登录态、历史记录和已调好的行情价格。

---

## EagleEye 相关接口

以下 `/eagleeye` 接口均使用与后台一致的 HTTP Basic Auth 鉴权：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` | 健康检查（无需鉴权） |
| `GET /eagleeye` | 打开在线行情调价与引擎开关页面 |
| `GET /api/eagleeye/prices` | 读取当前 `prompts/prices.json` 内容与修改时间 |
| `PUT /api/eagleeye/prices` | 校验并原子保存价格库配置，立即热生效 |
| `PATCH /api/eagleeye/enabled` | 单独热切换 EagleEye 引擎开关，请求体 `{"enabled": true/false}` |

---

## 本地测试

```bash
# 运行核心引擎内置自测
python src/eagleeye_engine.py

# 运行完整回归测试套件
python -m unittest discover -s tests -v
```

---

## 致谢

本项目基于开源项目 [Usagi-org/ai-goofish-monitor](https://github.com/Usagi-org/ai-goofish-monitor) 二次开发，感谢原作者提供的抓取框架、Web 后台与多渠道通知底座。
