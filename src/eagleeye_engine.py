#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EagleEye-V8 确定性算价与风控引擎（适配 Usagi-org/ai-goofish-monitor）
====================================================================
核心设计原则：
1. 职责解耦：多模态大模型只负责“看图+读文案”提取客观事实（Prompt 瘦身 85%）；
   所有白名单核验、黑名单拦截、加价陷阱识别、A7主板封顶、整数算价、讲价上限(Dmax)
   和通道判定全部由本模块用确定性 Python 代码执行，彻底消除算术幻觉与规则漏放。
2. 无缝衔接第一阶段：直接读取 price_manager.html 导出的 prices.json，支持文件修改时间
   自动检测热更新——你在网页调完价上传覆盖 prices.json，无需重启监控即刻生效。
3. 零外部依赖：仅使用 Python 3.10+ 标准库，直接放进云服务器项目目录即可运行。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple


# ==============================================================================
# 1. 瘦身版纯事实提取 Prompt（仅约 1500 字，让视觉模型 100% 专注“看图+防坑”）
# ==============================================================================
SLIM_EXTRACTION_PROMPT = """你是二手台式机硬件信息提取专家。
你的唯一任务：仔细阅读商品标题、正文描述和实拍图片（尤其是鲁大师/GPU-Z/CPU-Z/任务管理器截图），客观提取硬件配置与交易事实，只输出一个 JSON 对象，不要输出任何额外文字或代码块标记。

【核心防错铁律】
1. 严禁估算任何价格，严禁计算总价，严禁脑补或修改型号！
2. 逐位核对截图中的数字：严禁把 RTX 3060 看成 4060、把 RX 6600 XT 看成 6750 XT、把 5600 看成 5600X、把 5800X 看成 5800X3D。截图模糊看不清就填 null 并标 text_only 或 missing。
3. 严查“不含显卡 / 加钱配显卡”陷阱：只要标题或正文写了“不带显卡”“无卡”“不含显卡”“显卡另算”“要显卡+XXX”“带卡加XXX”等，哪怕截图里有显卡，也必须填 gpu_included_in_listed_price = false，并把加价金额填入 extra_cost_for_gpu。
4. 区分“在售商品”与“卖家在用设备”：标题写“单主机/不含显示器”时，哪怕截图有显示器信息，bundle_accessories_included 必须为 false。
5. 仅当“CPU型号 / 显卡型号 / 含卡状态”出现严重矛盾时才填 text_image_conflict；若仅是内存/硬盘/主板/散热等次要描述不准或卖家记错，不要直接判冲突，按保守/较低档配置提取并在 minor_risks 中注明“卖家描述与截图存在偏差”。
6. 配置信息优先级以配置截图（系统属性/设备管理器/鲁大师/GPU-Z/BIOS等）为准，标题与正文描述做补充；只有当卖家明确说明“换了/升级了/改成/拆了/换成……”等明确变更时，才按卖家明确变更后的配置覆盖对应项。

【证据等级 evidence 只能选以下 6 个值之一】
verified（图中有系统截图或清晰标签直读）| corroborated（图文交叉一致）| text_only（仅文字无图证）| claimed_vague（只写i7级/电竞主机等模糊话术）| conflict（图文互相矛盾）| missing（完全找不到）

【必须严格输出的 JSON 结构】
{
  "is_complete_desktop": true,
  "not_desktop_reason": "若不是完整台式整机（如单件/拆卖/准系统/笔记本），写明原因，否则留空",
  "gpu_included_in_listed_price": true,
  "extra_cost_for_gpu": 0,
  "listed_vs_desc_price_mismatch": false,
  "cpu_raw": "精确型号字符串，如 i5-13600KF 或 7800X3D，找不到填 null",
  "cpu_evidence": "verified",
  "gpu_raw": "精确型号字符串（含品牌系列，不含华硕/微星等AIC后缀），如 RTX 4060 Ti 或 RX 6600 XT，找不到填 null",
  "gpu_vram_gb": 8,
  "gpu_evidence": "verified",
  "memory_gen": "DDR4 或 DDR5 或 null",
  "memory_total_gb": 32,
  "memory_channels": 2,
  "memory_evidence": "corroborated",
  "storage_gb": 1000,
  "storage_evidence": "corroborated",
  "motherboard_raw": "完整主板型号或芯片组，如 微星 MAG B760M MORTAR WIFI，找不到填 null",
  "psu_wattage": 650,
  "psu_brand_raw": "电源品牌及认证，如 海韵金牌650W 或 谷鑫650W，找不到填 null",
  "cooler_raw": "散热器描述，如 利民360水冷 或 普通风冷，找不到填 null",
  "shipping_fee": 0,
  "shipping_unknown": false,
  "negotiation_signal": "refused 或 urgent_neg 或 urgent 或 small 或 none",
  "negotiation_evidence": "命中的议价原文关键词（如 可小刀 / 急出 / 一口价），无则留空",
  "pickup_only": false,
  "pickup_city": "若要求自提，填城市名（如 成都 / 上海），否则留空",
  "bundle_accessories_included": false,
  "accessories_detected": ["仅在 bundle_accessories_included=true 时填写清晰可见的外设，如 27寸144Hz品牌电竞屏"],
  "has_internal_photo": true,
  "has_system_screenshot": true,
  "missing_shots": ["电源铭牌", "硬盘健康度"],
  "seller_type": {
    "persona": "个人玩家 或 发烧友 或 商家贩子 或 信息不足",
    "status": "PASS 或 FAIL 或 NEEDS_MANUAL_CHECK",
    "comment": "40字以内行为逻辑链说明"
  },
  "fatal_flags": [],
  "minor_risks": [],
  "major_risks": []
}

fatal_flags 仅在明确命中时填入对应代号：
- "off_platform"（要求微信/QQ/先款/定金/脱离闲鱼/多SKU低价引流）
- "es_or_mod_hardware"（仅限CPU明确标注ES/QS/测试版/不显/步进号，或显卡明确为移动版/魔改/白牌/显存虚标；严禁把固态硬盘型号里的SE如SP610 SE误判为ES）
- "text_image_conflict"（仅当 CPU型号 / 显卡型号 / 含卡状态 出现严重矛盾时填写；截图带显示器但正文不送显示器、或内存/硬盘/主板次要描述偏差严禁填此项）
- "stolen_or_stock_photo"（明显网图/盗图/多链接同图）
"""


# ==============================================================================
# 2. 第 0 步：零成本前置硬拦截器（在调用大模型之前直接过滤明显垃圾帖）
# ==============================================================================

# 命中任意一条直接拒审（不花 AI Token，100% 拦死“不带显卡 / 要显卡+3000 / 拆卖”）
PRE_FILTER_NO_GPU_PATTERNS = [
    r"(?:不带|不含|没有|去掉|拆除|拆掉|自备)\s*(?:独立)?显卡",
    r"(?<![有非])无\s*(?:独立)?显卡(?!\s*(?:维修|拆修|暗病|问题|故障|损坏|翻新|矿|烧|坏|异响|花屏|掉驱动|售后))",
    r"(?<![有非])无卡(?!顿|屏|死|住|退|滞|慢|机)|无独显|不含独显|不带独显|核显主机|亮机卡",
    r"(要|带|加|配|含)\s*(独立)?显卡\s*[+加另需补]\s*\d{2,5}(?!\s*(?:g|gb|t|tb|w|寸|核|线程|mhz))",
    r"显卡\s*(另算|另加|单算|单独算|加价|\+\s*\d{2,5}(?!\s*(?:g|gb|t|tb|w|寸|核|线程|mhz)))",
    r"(只出|单出|单卖)\s*(cpu|显卡|主板|内存|硬盘|机箱|电源|散热)",
    r"准系统|空机箱|到手机箱|拆卖|打包出配件",
]

# 明确残缺主机（无内存等核心件，无法开机，且内存估值极高易造成严重误判）
PRE_FILTER_INCOMPLETE_PATTERNS = [
    r"(?:不带|不含|拆掉|自备|去掉)\s*内存条?",
    r"(?<![有非])无\s*内存条?(?!\s*(?:维修|拆修|暗病|问题|故障|损坏|翻新|烧|坏|异响))",
]

# 明确矿卡/禁用系列正则（使用 ASCII 边界避免在中文连续文本中 \b 失效，并避免误杀 RX 6750 GRE/XT 与价格数字）
BLACKLIST_GPU_REGEXES = [
    (r"(?<![a-z0-9])gtx\s*1[06]\d{2}(?:\s*(?:ti|super|s))?(?![a-z0-9])", "NVIDIA GTX 10/16 系禁用矿卡"),
    (r"(?<![a-z0-9])rtx\s*[23]0\d{2}(?:\s*(?:ti|super|s))?(?![a-z0-9])", "NVIDIA RTX 20/30 系禁用矿卡"),
    (r"(?<![a-z0-9¥￥])(?:2060|2070|2080|3050|3060|3070|3080|3090)(?:\s*(?:ti|super|s))?(?![a-z0-9])(?!\s*(?:元|块|rmb|mhz|w(?![a-z0-9])))", "NVIDIA RTX 20/30 系禁用矿卡"),
    (r"(?<![a-z0-9])rx\s*5[5678]\d{2}(?:\s*xt)?(?![a-z0-9])", "AMD RX 5000 系禁用矿卡"),
    (r"(?<![a-z0-9])rx\s*6(?:500|600|650|700|800|900|950)(?:\s*(?:xt|gre))?(?![a-z0-9])", "AMD RX 6000 系禁用矿卡"),
    (r"(?<![a-z0-9])(?:6600|6650|6700|6800|6900|6950)\s*xt(?![a-z0-9])", "AMD RX 6000 系禁用矿卡"),
    (r"(?<![a-z0-9])(?:intel\s*)?arc\s*[ab]\d{3}(?![a-z0-9])", "Intel Arc 系列不在白名单"),
]


def pre_filter_listing(title: str, desc: str, listed_price: int) -> Tuple[bool, str, str]:
    """
    在调用 AI 之前执行的零成本硬过滤。
    返回: (should_reject, gate_code, reason)
    """
    text = f"{title or ''}\n{desc or ''}".lower()

    # 1. 检查“不带显卡 / 要显卡+3000 / 拆卖”陷阱
    for pat in PRE_FILTER_NO_GPU_PATTERNS:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            hit = m.group(0)
            return True, "G02", f"[REJECT] 前置硬拦截(G02)：文案命中「{hit}」，非完整含独显整机或存在显卡另加价陷阱，直接跳过 AI 分析。"

    # 1b. 检查“无内存 / 不带内存”残缺整机陷阱
    for pat in PRE_FILTER_INCOMPLETE_PATTERNS:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            hit = m.group(0)
            return True, "G01", f"[REJECT] 前置硬拦截(G01)：文案命中「{hit}」，核心配件缺失，非完整台式整机，直接跳过 AI 分析。"

    # 2. 明显低价引流（整机挂价低于 1200 元几乎必为引流/单件/老古董）
    if listed_price and 0 < listed_price < 1200:
        return True, "G07b", f"[REJECT] 前置硬拦截(G07b)：挂价 ¥{listed_price} 明显低于白名单整机合理下限，疑似低价引流或非整机。"

    # 3. 标题或正文中明确出现禁用矿卡型号（闲鱼标题常被截断，显卡多在正文；先剔除“不是4060”类否定提及再判断白名单线索）
    text_for_wl = re.sub(
        r"(?:不是|并非|非)\s*(?:rtx|rx)?\s*(?:4060|4070|5060|5070|6750|7650|7700|7800|7900|9060|9070)\w*",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    has_whitelist_hint = bool(
        re.search(r"(4060|4070|5060|5070|6750|7650|7700|7800|7900|9060|9070)", text_for_wl)
    )
    if not has_whitelist_hint:
        for pat, desc_msg in BLACKLIST_GPU_REGEXES:
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                return True, "G15", f"[REJECT] 前置硬拦截(G15)：文案明确包含禁用/非白名单显卡「{m.group(0).upper()}」（{desc_msg}）。"

    return False, "", ""


# ==============================================================================
# 3. 核心确定性算价与风控引擎
# ==============================================================================

def _norm_model(s: Optional[str]) -> str:
    """将型号字符串标准化：转大写、去除多余空格与常见品牌/修饰后缀"""
    if not s:
        return ""
    txt = str(s).upper().strip()
    # 移除常见品牌前缀与显卡 AIC 后缀，但不改变任何数字与后缀代号(TI/SUPER/XT/GRE/KF/X3D)
    noise_words = [
        "NVIDIA", "GEFORCE", "AMD", "RADEON", "INTEL", "CORE", "RYZEN",
        "英特尔", "超威", "锐龙", "酷睿", "处理器", "台式机", "盒装", "散片",
        "华硕", "微星", "技嘉", "七彩虹", "影驰", "索泰", "耕升", "映众", "铭瑄", "蓝宝石", "讯景", "撼讯", "盈通",
        "GAMING", "VENTUS", "DUAL", "DUO", "TUF", "ROG", "STRIX", "AORUS", "EAGLE", "ULTRA", "PLUS", "PRO", "MAX", "OC",
        "战斧", "魔龙", "万图师", "雪豹", "金属大师", "星曜", "ADOC", "大地之神", "樱瞳", "冰猎鹰", "雪鹰", "电竞叛客", "追风",
    ]
    for w in noise_words:
        if any("\u4e00" <= ch <= "\u9fff" for ch in w):
            txt = txt.replace(w, " ")
        else:
            txt = re.sub(rf"(?<![A-Z0-9]){re.escape(w)}(?![A-Z0-9])", " ", txt)
    # 规范常见连写：RTX4060TI -> RTX 4060 TI，RX6750XT -> RX 6750 XT，4060TI8G -> 4060 TI 8G
    txt = re.sub(r"(RTX|GTX|RX)(\d)", r"\1 \2", txt)
    txt = re.sub(r"(TI\s+SUPER|SUPER|TI|XTX|XT|GRE)(\d+\s*G(?:B)?)(?![A-Z0-9])", r"\1 \2", txt)
    txt = re.sub(r"(\d)(TI\s+SUPER|SUPER|TI|XTX|XT|GRE)(?![A-Z0-9])", r"\1 \2", txt)
    txt = re.sub(r"(\d+)\s*GB(?![A-Z0-9])", r"\1G", txt)
    txt = re.sub(r"[-_/]+", "-", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _extract_cpu_signature(s: Optional[str]) -> str:
    """
    从任意系统截图/卖家文案中精确抽取 CPU 核心型号代号：
    - Intel: 如 '英特尔 酷睿 12th Gen i5-14600KF 十四核' -> 'I5-14600KF'；裸型号 '13600KF' -> '13600KF'
    - AMD:   如 'AMD Ryzen 7 7800X3D 8-Core Processor 八核' -> '7800X3D'
    绝不模糊近似（5600 != 5600X，5800X != 5800X3D，14600K != 14600KF）。
    """
    if not s:
        return ""
    cleaned = str(s).upper().strip()
    cleaned = re.sub(r"\((?:R|TM)\)", " ", cleaned)
    cleaned = re.sub(r"(?<![A-Z0-9])\d{1,2}(?:TH|ST|ND|RD)\s+GEN(?![A-Z0-9])", " ", cleaned)
    cleaned = re.sub(r"\d{1,2}代", " ", cleaned)
    cleaned = re.sub(r"(?<![A-Z0-9])\d+\s*-?\s*CORE(?![A-Z0-9])", " ", cleaned)
    cleaned = re.sub(r"(?<![A-Z0-9])(?:PROCESSOR|CPU)(?![A-Z0-9])", " ", cleaned)
    cleaned = re.sub(r"@\s*[\d.]+\s*GHZ(?![A-Z0-9])", " ", cleaned)
    cleaned = re.sub(r"[一二三四五六七八九十百\d]+核(?:\d+线程)?", " ", cleaned)

    # 1. 优先精确抽取 Intel 酷睿代号（i3/i5/i7/i9 + 4~5位型号 + 可选字母后缀）
    m_intel = re.search(r"(?<![A-Z0-9])(I[3579])[-\s]?(\d{4,5}[A-Z]{0,3})(?![A-Z0-9])", cleaned)
    if m_intel:
        return f"{m_intel.group(1)}-{m_intel.group(2)}"

    # 1b. 兼容闲鱼常见省略 i5/i7/i9 前缀的 Intel 12/13/14 代裸型号（如 13600KF / 14700F / 12400F）
    m_intel_bare = re.search(r"(?<![A-Z0-9])(1[234]\d{3}(?:KS|KF|K|F|T)?)(?![A-Z0-9])", cleaned)
    if m_intel_bare:
        return m_intel_bare.group(1)

    # 2. 精确抽取 AMD 锐龙代号（如 5600 / 5600X / 5700X3D / 7800X3D / 9700X / 9800X3D / 9950X3D）
    m_amd = re.search(r"(?<![A-Z0-9])([35789]\d{3}(?:X3D|XT|X|GE|G|F)?)(?![A-Z0-9])", cleaned)
    if m_amd:
        return m_amd.group(1)

    # 3. 兜底回退到清洗后字符串
    target = _norm_model(cleaned)
    target = re.sub(r"^(?:R[3579]|[3579])[-\s]+(?=\d{4})", "", target)
    target = re.sub(r"(?<![A-Z0-9])(I[3579])\s+(\d{4,5}[A-Z]*)(?![A-Z0-9])", r"\1-\2", target)
    return target


def _extract_gpu_signature(s: Optional[str], vram_gb: Optional[int] = None) -> Tuple[str, str, str, str]:
    """
    从任意带品牌花名的显卡字符串中精确抽取核心签名: (brand, model_num, suffix, vram_tag)
    例：
    - '微星 5060 Ti 万图师 OC PLUS' + vram_gb=8 -> ('', '5060', 'TI', '8G')
    - 'NVIDIA GeForce RTX 4070 SUPER (12GB)'   -> ('RTX', '4070', 'SUPER', '12G')
    - '盈通 rx9060xt 8g'                       -> ('RX', '9060', 'XT', '8G')
    严禁跨型号近似（5060 != 5060 TI，6600 XT != 6750 XT，9070 != 9070 XT != 9070 GRE）。
    """
    if not s:
        return "", "", "", ""
    txt = str(s).upper().strip()
    # 规范常见连写，便于正则抽取（支持中英无空格与 5060Ti8G 连写）
    txt = re.sub(r"(RTX|GTX|RX)(\d)", r"\1 \2", txt)
    txt = re.sub(r"(TI\s+SUPER|SUPER|TI|XTX|XT|GRE)(\d+\s*G(?:B)?)(?![A-Z0-9])", r"\1 \2", txt)
    txt = re.sub(r"(\d)(TI\s+SUPER|SUPER|TI|XTX|XT|GRE)(?![A-Z0-9])", r"\1 \2", txt)
    txt = re.sub(r"(\d+)\s*GB(?![A-Z0-9])", r"\1G", txt)

    brand = ""
    if re.search(r"(?<![A-Z0-9])RTX(?![A-Z0-9])", txt):
        brand = "RTX"
    elif re.search(r"(?<![A-Z0-9])GTX(?![A-Z0-9])", txt):
        brand = "GTX"
    elif re.search(r"(?<![A-Z0-9])RX(?![A-Z0-9])", txt):
        brand = "RX"

    # 抽取 4 位显卡核心数字及紧跟的精确后缀（TI SUPER / SUPER / TI / XTX / XT / GRE）
    m_core = re.search(
        r"(?<![A-Z0-9])([1-9]\d{3})(?![A-Z0-9])(?:\s*[-]?\s*(TI\s+SUPER|SUPER|TI|XTX|XT|GRE)(?![A-Z0-9]))?",
        txt,
    )
    model_num = m_core.group(1) if m_core else ""
    suffix = re.sub(r"\s+", " ", m_core.group(2)).strip() if (m_core and m_core.group(2)) else ""

    # 抽取显存容量（优先文本自带，其次 vram_gb 参数）
    vram_tag = ""
    m_vram = re.search(r"(?<![A-Z0-9])(4|6|8|10|12|16|20|24|32)\s*G(?![A-Z0-9])", txt)
    if m_vram:
        vram_tag = f"{m_vram.group(1)}G"
    elif isinstance(vram_gb, (int, float)) and int(vram_gb) > 0:
        vram_tag = f"{int(vram_gb)}G"

    return brand, model_num, suffix, vram_tag


class EagleEyeEngine:
    """
    热加载 price_manager.html 导出的 prices.json，对 AI 提取的事实 JSON 执行确定性判定。
    """

    def __init__(self, prices_json_path: str):
        self.prices_json_path = prices_json_path
        self._last_mtime: float = 0.0
        self.cfg: Dict[str, Any] = {}
        self.reload_if_needed(force=True)

    def reload_if_needed(self, force: bool = False) -> None:
        """检测 prices.json 是否被更新，有变动则自动热重载"""
        if not os.path.exists(self.prices_json_path):
            raise FileNotFoundError(f"未找到价格配置文件: {self.prices_json_path}")
        mtime = os.path.getmtime(self.prices_json_path)
        if force or mtime > self._last_mtime:
            with open(self.prices_json_path, "r", encoding="utf-8") as f:
                self.cfg = json.load(f)
            self._last_mtime = mtime

    def is_enabled(self) -> bool:
        """检查 prices.json 中由网页 UI 控制的 EagleEye 引擎总开关（默认开启）"""
        self.reload_if_needed()
        raw = self.cfg.get("params", {}).get("eagleeyeEnabled", True)
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() not in ("0", "false", "no", "off")

    # ---------- 精确查表方法（绝不近似套价、绝不脑补） ----------

    def _match_cpu(self, cpu_raw: Optional[str]) -> Optional[Dict[str, Any]]:
        if not cpu_raw:
            return None
        in_sig = _extract_cpu_signature(cpu_raw)
        if not in_sig:
            return None

        for item in self.cfg.get("cpus", []):
            cand_sig = _extract_cpu_signature(item["model"])
            if in_sig == cand_sig:
                return item
            if in_sig.replace("-", " ") == cand_sig.replace("-", " "):
                return item
            # 兼容省略 i3/i5/i7/i9 前缀的 Intel 裸型号（如 13600KF 精确匹配 I5-13600KF）
            if "-" not in in_sig and re.match(r"^I[3579]-", cand_sig):
                if cand_sig.split("-", 1)[1] == in_sig:
                    return item
        return None

    def _is_blacklisted_gpu(self, gpu_raw: Optional[str]) -> Optional[str]:
        if not gpu_raw:
            return None
        raw_low = str(gpu_raw).lower()
        # 如果明确是白名单里的 6750 GRE / 6750 XT，放行去查白名单
        if re.search(r"6750\s*(gre|xt)", raw_low):
            return None
        for pat, reason in BLACKLIST_GPU_REGEXES:
            if re.search(pat, raw_low, flags=re.IGNORECASE):
                return reason
        return None

    def _match_gpu(self, gpu_raw: Optional[str], vram_gb: Optional[int]) -> Optional[Dict[str, Any]]:
        if not gpu_raw:
            return None
        in_brand, in_num, in_suffix, in_vram = _extract_gpu_signature(gpu_raw, vram_gb)
        gpus = self.cfg.get("gpus", [])

        # 1. 优先通过核心签名精确匹配（无视品牌花名与省略的 RTX/RX 前缀）
        if in_num:
            same_core: List[Tuple[str, Dict[str, Any]]] = []
            for item in gpus:
                wl_brand, wl_num, wl_suffix, wl_vram = _extract_gpu_signature(item["model"])
                if wl_num != in_num or wl_suffix != in_suffix:
                    continue
                if in_brand and wl_brand and in_brand != wl_brand:
                    continue
                same_core.append((wl_vram, item))

            if same_core:
                if in_vram:
                    # 1a. 显存版本精确一致
                    for wl_vram, item in same_core:
                        if wl_vram == in_vram:
                            return item
                    # 1b. 若白名单基础款未写显存（如 RTX 4060 / RTX 4060 Ti 默认 8G），仅在无冲突显存项时匹配基础款
                    base_items = [item for wl_vram, item in same_core if not wl_vram]
                    if base_items:
                        return min(base_items, key=lambda x: int(x["price"]))
                else:
                    # 1c. 卖家未写显存时，保守取同核心型号中价格最低（最小显存）版本
                    same_core.sort(key=lambda x: int(x[1]["price"]))
                    return same_core[0][1]

        # 2. 兜底：标准化全等比对（兼容非 4 位数字的自定义显卡名称）
        norm_in = _norm_model(gpu_raw)
        vram_tag = f"{int(vram_gb)}G" if isinstance(vram_gb, (int, float)) and vram_gb > 0 else ""
        candidates_in = [norm_in]
        if vram_tag and vram_tag not in norm_in:
            candidates_in.insert(0, f"{norm_in} {vram_tag}")
        for cand_str in candidates_in:
            for item in gpus:
                if cand_str == _norm_model(item["model"]):
                    return item

        return None

    def _match_storage(self, storage_gb: Optional[int]) -> Tuple[str, int]:
        """按硬盘容量映射到 A3 规格表（覆盖 466-476G->512G, 931-953G->1T 等换算）"""
        st_list = self.cfg.get("storage", [])
        if not st_list:
            return "未知硬盘", 0
        gb = int(storage_gb or 0)
        if gb <= 0:
            # 保守取最低档
            lowest = min(st_list, key=lambda x: int(x["price"]))
            return lowest["key"], int(lowest["price"])

        def parse_gb(key: str) -> int:
            k = key.upper()
            m_t = re.search(r"(\d+(?:\.\d+)?)\s*T", k)
            if m_t:
                return int(float(m_t.group(1)) * 1000)
            m_g = re.search(r"(\d+)\s*G", k)
            if m_g:
                return int(m_g.group(1))
            return 0

        # 按标称容量从高到低匹配（允许 10% 实际容量换算余量，如 931G 命中 1000G）
        parsed = sorted([(parse_gb(s["key"]), s) for s in st_list], key=lambda x: x[0], reverse=True)
        for cap_gb, item in parsed:
            if cap_gb > 0 and gb >= int(cap_gb * 0.88):
                return item["key"], int(item["price"])
        lowest = min(st_list, key=lambda x: int(x["price"]))
        return lowest["key"], int(lowest["price"])

    def _match_memory(
        self,
        mem_gen: Optional[str],
        total_gb: Optional[int],
        channels: Optional[int],
        platform: str = "",
    ) -> Tuple[str, int]:
        mem_list = self.cfg.get("memory", [])
        if not mem_list:
            return "未知内存", 0
        default_gen = "DDR5" if platform == "AM5" else "DDR4"
        gen = (mem_gen or default_gen).upper()
        if gen not in ("DDR4", "DDR5"):
            gen = default_gen
        gb = int(total_gb or 16)
        # 2 根或 4 根均按双通道计价；未确认时保守按单根
        ch = 2 if channels in (2, 4) else 1

        # 构造目标规格键，如 DDR4 2x16G 或 DDR4 1x16G
        per_stick = gb // ch if ch == 2 else gb
        target_key = f"{gen} {ch}x{per_stick}G".upper()
        for m in mem_list:
            if m["key"].upper().replace("×", "X") == target_key:
                return m["key"], int(m["price"])

        # 若未配置单根规格但识别为单根，保守取同代数最接近且不超过的档位折价
        same_gen = [m for m in mem_list if gen in m["key"].upper()]
        pool = same_gen if same_gen else mem_list
        if ch == 1 and gb <= 16:
            lowest = min(pool, key=lambda x: int(x["price"]))
            # 单条 16G 不可直接套双 8G 上限，保守取 85%
            return f"{gen} 单根{gb}G(保守)", int(int(lowest["price"]) * 0.85)
        if gb >= 32:
            highest = max(pool, key=lambda x: int(x["price"]))
            return highest["key"], int(highest["price"])
        lowest = min(pool, key=lambda x: int(x["price"]))
        return lowest["key"], int(lowest["price"])

    def _calc_motherboard_ref_price(self, mb_raw: Optional[str], platform: str) -> Optional[int]:
        if not mb_raw:
            return None
        mb_up = re.sub(r"\s+", " ", str(mb_raw).upper()).strip()
        plat_key = "am5" if platform == "AM5" else "am4" if platform == "AM4" else "intel"
        rows = self.cfg.get("motherboards", {}).get(plat_key, [])
        chipsets = ["H610", "B660", "B760", "Z690", "Z790", "A520", "B450", "B550", "X570", "A620", "B650", "B850", "X670", "X870"]

        # 1a. 优先精确/正向包含命中代表型号（文案包含完整型号名）
        for r in rows:
            for model in r.get("models", []):
                if model.upper() in mb_up:
                    return int(r["price"])

        # 1b. 反向包含仅在输入包含明确芯片组且带有具体型号信息时启用（防止仅写“华硕/微星”误命中首条 H610）
        matched_chipset = next((cs for cs in chipsets if cs in mb_up), None)
        if matched_chipset and len(mb_up) >= len(matched_chipset) + 3:
            for r in rows:
                for model in r.get("models", []):
                    if mb_up in model.upper():
                        return int(r["price"])

        # 2. 按芯片组兜底（宁严勿松，取同芯片组最低参考价）
        if matched_chipset:
            matched_prices = [int(r["price"]) for r in rows if matched_chipset in r.get("tier", "").upper()]
            if matched_prices:
                return min(matched_prices)
        return None

    def _determine_a5(self, mb_raw: Optional[str], psu_brand_raw: Optional[str], cooler_raw: Optional[str], platform: str) -> Tuple[str, int]:
        a5 = self.cfg.get("bundleA5", {})
        low_p = int(a5.get("low", 200))
        base_p = int(a5.get("base", 400))
        high_p = int(a5.get("high", 800))
        cap_low = int(a5.get("capLowMax", 200))
        cap_base = int(a5.get("capBaseMax", 400))

        psu_txt = str(psu_brand_raw or "")
        cooler_txt = str(cooler_raw or "")
        mb_txt = str(mb_raw or "")
        all_txt = f"{mb_txt} {psu_txt} {cooler_txt}".upper()

        psu_up = psu_txt.upper()
        cooler_up = cooler_txt.upper()
        # 杂牌电源一票压回 low
        for junk in a5.get("junkPsuBrands", []):
            if junk and junk.upper() in all_txt:
                return "low", low_p

        has_gold = any(b.upper() in psu_up for b in a5.get("goldPsuBrands", [])) or ("金牌" in psu_txt)
        chipset_tokens = ("Z690", "Z790", "X570", "X670", "X870", "B650", "B760", "B850")
        cooler_high_tokens: List[str] = []
        for elem in a5.get("highElements", []):
            if not elem:
                continue
            elem_up = str(elem).upper()
            if any(cs in elem_up for cs in chipset_tokens):
                continue
            for part in re.split(r"[/、,，]+", elem_up):
                part = part.strip()
                if len(part) >= 2:
                    cooler_high_tokens.append(part)
        has_water = ("水冷" in cooler_txt) or any(tok in cooler_up for tok in cooler_high_tokens)
        mb_ref = self._calc_motherboard_ref_price(mb_raw, platform)

        if mb_ref is None:
            return ("base", base_p) if (mb_raw and has_gold) else ("low", low_p)
        if mb_ref <= cap_low:
            return ("base", base_p) if has_gold else ("low", low_p)
        if mb_ref <= cap_base:
            return "base", base_p
        # 主板参考价 > cap_base，且同时有金牌电源与品牌水冷才允许 high
        if has_gold and has_water:
            return "high", high_p
        return "base", base_p

    def _calc_accessories(
        self,
        included: bool,
        detected_list: List[str],
        listing_text: str = "",
    ) -> int:
        if not included or not detected_list:
            return 0
        acc = self.cfg.get("accessories", {})
        cap = int(acc.get("cap", 600))
        listing_low = (listing_text or "").lower()
        entries = [str(x).strip().lower() for x in detected_list if str(x).strip()]
        if not entries:
            return 0

        cat_aliases = {
            "monitor": ["显示器", "电竞屏", "办公屏", "高刷屏", "曲面屏", "带鱼屏"],
            "keyboard": ["键盘", "键鼠"],
            "mouse": ["鼠标", "键鼠"],
            "audio": ["耳机", "耳麦", "音响", "音箱"],
        }
        high_end_excludes = [str(k).strip().lower() for k in acc.get("highEndExcludes", []) if str(k).strip()]

        total = 0
        for cat in acc.get("categories", []):
            if not cat.get("enabled"):
                continue
            cat_id = str(cat.get("id", "")).lower()
            items = cat.get("items", [])
            if not items:
                continue

            # 若文案明确排除显示器（如“不含显示器”），不计入显示器加价
            if cat_id == "monitor" and re.search(r"(?:不含|不带|无|不送|不要)\s*显示器", listing_low):
                continue

            cat_name_parts = [p.strip().lower() for p in re.split(r"[/、,，\s]+", str(cat.get("name", ""))) if len(p.strip()) >= 2]
            belongs_tokens = set(cat_name_parts + cat_aliases.get(cat_id, []))
            for item in items:
                for p in re.split(r"[/、,，]+", str(item.get("name", ""))):
                    p = p.strip().lower()
                    if len(p) >= 2:
                        belongs_tokens.add(p)

            # 只检查属于该品类的外设条目，防止跨品类标签（如“罗技鼠标”误触发键盘）串扰
            cat_entries = [
                e for e in entries
                if any(tok in e for tok in belongs_tokens)
                and not any(ex in e for ex in high_end_excludes)
            ]
            if not cat_entries:
                continue

            best_cat_price = 0
            matched_specific = False
            for entry in cat_entries:
                for item in items:
                    item_name_parts = [
                        p.strip().lower()
                        for p in re.split(r"[/、,，]+", str(item.get("name", "")))
                        if len(p.strip()) >= 2
                    ]
                    item_tags = [str(t).strip().lower() for t in item.get("tags", []) if len(str(t).strip()) >= 2]
                    specific_keywords = item_name_parts + item_tags
                    spec_low = str(item.get("spec", "")).lower()
                    is_hit = any(k in entry for k in specific_keywords)
                    # 显示器高刷特征兜底：若条目含 144Hz+/电竞 但未命中品牌标签，匹配入门电竞屏档位
                    if not is_hit and cat_id == "monitor" and not item_tags and ("144hz" in spec_low or "电竞" in str(item.get("name", ""))):
                        if re.search(r"(?:144|165|170|180|240|280|360)\s*hz|电竞", entry):
                            is_hit = True
                    if is_hit:
                        matched_specific = True
                        best_cat_price = max(best_cat_price, int(item.get("price", 0)))

            if not matched_specific:
                # 仅命中品类大名（如“普通显示器”/“送键鼠”），保守按该品类最低档计价
                best_cat_price = min(int(item.get("price", 0)) for item in items)

            total += best_cat_price
        return min(total, cap)

    def _make_reject(self, gate: str, reason: str, extracted: Dict[str, Any], risk_tags: Optional[List[str]] = None) -> Dict[str, Any]:
        base_ver = str(self.cfg.get("params", {}).get("version", "EagleEye-V8")).replace("-DESKTOP", "")
        return {
            "prompt_version": base_ver,
            "decision_channel": "REJECT",
            "is_recommended": False,
            "ai_match": 0,
            "score_breakdown": {"price": 0, "config": 0, "complete": 0, "risk": 0},
            "price_calc": {"S": 0, "T1": 0, "T2": 0, "M": 0, "P0": 0, "D_total": 0, "P_eff": 0, "negotiation_evidence": ""},
            "reason": f"[REJECT-{gate}] {reason}",
            "risk_tags": risk_tags or [gate],
            "criteria_analysis": {
                "seller_type": extracted.get("seller_type") or {"status": "NEEDS_MANUAL_CHECK", "persona": "信息不足", "comment": "已由前置闸门否决"},
                "gate_hit": {"status": "FAIL", "comment": f"{gate}: {reason}"[:40]},
            },
        }

    # ---------- 主评估入口 ----------

    def evaluate(self, listing: Dict[str, Any], extracted: Dict[str, Any]) -> Dict[str, Any]:
        """
        listing: {"title": str, "desc": str, "price": int}
        extracted: 多模态 AI 按 SLIM_EXTRACTION_PROMPT 输出的 JSON 字典
        返回: 100% 兼容 ai-goofish-monitor 的最终判定字典
        """
        self.reload_if_needed()
        params = self.cfg.get("params", {})
        base_ver = str(params.get("version", "EagleEye-V8")).replace("-DESKTOP", "")

        listed_price = int(listing.get("price") or 0)
        title = str(listing.get("title") or "")
        desc = str(listing.get("desc") or "")

        # === 第 0 步：文案二次兜底拦截（防止 AI 漏看“不带显卡 / 要显卡+3000”） ===
        pre_rej, pre_gate, pre_reason = pre_filter_listing(title, desc, listed_price)
        if pre_rej:
            return self._make_reject(pre_gate, pre_reason.replace("[REJECT] ", ""), extracted)

        # === 第 1 步：确定性事实闸门（G01 - G15） ===
        if not extracted.get("is_complete_desktop", True):
            return self._make_reject("G01", f"非完整台式整机：{extracted.get('not_desktop_reason') or '配件缺失'}", extracted)

        if extracted.get("gpu_included_in_listed_price") is False or int(extracted.get("extra_cost_for_gpu") or 0) > 0:
            extra = int(extracted.get("extra_cost_for_gpu") or 0)
            msg = f"挂价 ¥{listed_price} 不含显卡（需另加 ¥{extra}），属不含独显/加价陷阱" if extra > 0 else "挂价不含独立显卡，非完整整机"
            return self._make_reject("G02", msg, extracted)

        if extracted.get("listed_vs_desc_price_mismatch"):
            return self._make_reject("G07b", "页面挂价与正文明确标价严重不符（低价引流陷阱）", extracted)

        fatal_flags = set(extracted.get("fatal_flags") or [])
        if "off_platform" in fatal_flags:
            return self._make_reject("G10", "要求脱离平台交易、先款、定金或多SKU低价引流", extracted)
        if "es_or_mod_hardware" in fatal_flags:
            return self._make_reject("G04", "命中 ES/QS 测试版 CPU 或魔改/移动版/白牌显卡", extracted)
        has_text_image_conflict = "text_image_conflict" in fatal_flags

        # G15 矿卡黑名单硬拦截（最高优先级，绝不近似套价）
        gpu_raw = extracted.get("gpu_raw")
        blacklist_hit = self._is_blacklisted_gpu(gpu_raw)
        if blacklist_hit:
            return self._make_reject("G15", f"显卡「{gpu_raw}」命中禁用黑名单（{blacklist_hit}），禁止算价", extracted)

        # G06 检查缺失/模糊（可回退 REVIEW，但如果明确读出了型号且不在白名单则直接 G03 REJECT）
        cpu_raw = extracted.get("cpu_raw")
        cpu_ev = extracted.get("cpu_evidence", "missing")
        gpu_ev = extracted.get("gpu_evidence", "missing")

        cpu_obj = self._match_cpu(cpu_raw)
        gpu_obj = self._match_gpu(gpu_raw, extracted.get("gpu_vram_gb"))

        if cpu_raw and not cpu_obj and cpu_ev not in ("claimed_vague", "missing"):
            return self._make_reject("G03", f"CPU「{cpu_raw}」不在 A1 白名单中，严禁自行估价或近似套价", extracted)
        if gpu_raw and not gpu_obj and gpu_ev not in ("claimed_vague", "missing"):
            return self._make_reject("G03", f"显卡「{gpu_raw}」不在 A2 白名单中，严禁自行估价或近似套价", extracted)
        if not cpu_obj or not gpu_obj:
            return self._make_reject("G06", f"CPU({cpu_raw}) 或 显卡({gpu_raw}) 信息缺失/模糊，无法核验白名单", extracted)

        # G05 平台与内存/主板物理冲突校验
        platform = cpu_obj["platform"]
        mem_gen = (extracted.get("memory_gen") or "").upper()
        mb_up = str(extracted.get("motherboard_raw") or "").upper()
        if platform == "AM5" and (mem_gen == "DDR4" or re.search(r"A520|B450|B550|X570|H610|B660|B760|Z690|Z790|B860|Z890", mb_up)):
            return self._make_reject("G05", f"AM5 平台({cpu_obj['model']})与 DDR4/非AM5 主板冲突", extracted)
        if platform == "AM4" and (mem_gen == "DDR5" or re.search(r"A620|B650|B850|X670|X870|H610|B660|B760|Z690|Z790|B860|Z890", mb_up)):
            return self._make_reject("G05", f"AM4 平台({cpu_obj['model']})与 DDR5/非AM4 主板冲突", extracted)
        if platform == "LGA1700" and re.search(r"A520|B450|B550|X570|A620|B650|B850|X670|X870", mb_up):
            return self._make_reject("G05", f"Intel 平台({cpu_obj['model']})与 AMD 主板冲突", extracted)

        # === 第 2 步：Python 0 误差整数算价 ===
        cpu_price = int(cpu_obj["price"])
        gpu_price = int(gpu_obj["price"])
        st_key, st_price = self._match_storage(extracted.get("storage_gb"))
        mem_key, mem_price = self._match_memory(
            mem_gen,
            extracted.get("memory_total_gb"),
            extracted.get("memory_channels"),
            platform=platform,
        )
        a5_tier, a5_price = self._determine_a5(
            extracted.get("motherboard_raw"),
            extracted.get("psu_brand_raw"),
            extracted.get("cooler_raw"),
            platform,
        )
        acc_price = self._calc_accessories(
            bool(extracted.get("bundle_accessories_included")),
            extracted.get("accessories_detected") or [],
            listing_text=f"{title}\n{desc}",
        )

        S = cpu_price + gpu_price + st_price + mem_price + a5_price + acc_price
        t1_pct = int(params.get("t1Pct", 94))
        t2_pct = int(params.get("t2Pct", 90))
        d_max = int(params.get("dMax", 400))

        T1 = (t1_pct * S + 50) // 100
        T2 = (t2_pct * S + 50) // 100
        shipping = int(extracted.get("shipping_fee") or 0)
        P0 = listed_price + shipping

        # C4 讲价额（代码级硬锁：绝不可能超过 d_max！）
        neg_sig = str(extracted.get("negotiation_signal") or "none").lower()
        neg_ev = str(extracted.get("negotiation_evidence") or "").strip()
        if neg_sig == "refused":
            D_total = 0
        elif neg_sig == "urgent_neg":
            D_total = int(params.get("dUrgentNeg", 400))
        elif neg_sig == "urgent":
            D_total = int(params.get("dUrgent", 300))
        elif neg_sig == "small":
            D_total = int(params.get("dSmall", 200))
        elif T1 < P0 <= T1 + d_max:
            D_total = int(params.get("dFallbackStrong", 100)) if (P0 - T1) <= 100 else int(params.get("dFallbackWeak", 50))
            neg_ev = "兜底议价"
        else:
            D_total = 0

        # 绝对硬上限锁死，彻底杜绝“上限400却讲1000”
        D_total = max(0, min(D_total, d_max))
        P_eff = P0 - D_total

        # 拼装逐项配件明细（供 G08 / G09 拒审与正常推送共用，一眼看清每个配件计价）
        acc_detail = f" + 外设(¥{acc_price})" if acc_price > 0 else ""
        breakdown_str = (
            f"CPU:{cpu_obj['model']}(¥{cpu_price}) + 显卡:{gpu_obj['model']}(¥{gpu_price})"
            f" + 内存:{mem_key}(¥{mem_price}) + 硬盘:{st_key}(¥{st_price})"
            f" + 其他:{a5_tier}(¥{a5_price}){acc_detail} = S(¥{S})"
        )

        # 价格闸门 G08 & G09（附带完整单品估价明细）
        if P0 > S:
            return self._make_reject("G08", f"挂价 P0=¥{P0} 已超过配置总价值上限 S=¥{S} | 明细: {breakdown_str}", extracted)
        if P0 > T1 + d_max:
            return self._make_reject("G09", f"挂价 P0=¥{P0} 超出 T1+Dmax(¥{T1 + d_max})，谈满 ¥{d_max} 仍不达标 | 明细: {breakdown_str}", extracted)
        if P_eff > T1:
            return self._make_reject("G09", f"谈后 P_eff=¥{P_eff}(挂价¥{P0}-讲价¥{D_total}) 仍高于捡漏线 T1=¥{T1} | 明细: {breakdown_str}", extracted)

        # A5 高配惩罚复算
        penalty_triggered = False
        if a5_tier == "high" and self.cfg.get("bundleA5", {}).get("highPenaltyEnabled", True):
            base_a5 = int(self.cfg.get("bundleA5", {}).get("base", 400))
            S_base = S - a5_price + base_a5
            T1_base = (t1_pct * S_base + 50) // 100
            if P_eff > T1_base:
                return self._make_reject("G09", f"触发高配惩罚复算：按 base 档 S=¥{S_base}/T1=¥{T1_base} 核算后 P_eff=¥{P_eff} 超线 | 明细: {breakdown_str}", extracted)
            penalty_triggered = True

        # === 第 3 步：可回退闸门 & 评分器（E1 - E4） ===
        review_reasons: List[str] = []
        risk_tags: List[str] = list(extracted.get("minor_risks") or []) + list(extracted.get("major_risks") or [])

        if has_text_image_conflict:
            review_reasons.append("G07图文存在核心矛盾已按保守档核算")
            risk_tags.append("图文偏差")

        if "stolen_or_stock_photo" in fatal_flags:
            review_reasons.append("G07疑似网图/复用图")

        # G11 电源功率检查（基于归一化 CPU 型号，自动覆盖新增的 i7/i9 及 13600/14600K 系列）
        cpu_sig = _extract_cpu_signature(cpu_obj["model"])
        is_high_power_intel = bool(re.match(r"^(?:I[79]-\d{5}[A-Z]*|I5-(?:13600|14600)K[A-Z]*)$", cpu_sig))
        psu_w = int(extracted.get("psu_wattage") or 0)
        rec_psu_m = re.search(r"(\d+)", str(gpu_obj.get("psu", "550")))
        rec_psu = int(rec_psu_m.group(1)) if rec_psu_m else 550
        if is_high_power_intel:
            rec_psu += 100
        if psu_w > 0 and psu_w < (rec_psu * 80 // 100):
            review_reasons.append(f"G11电源{psu_w}W低于建议{rec_psu}W的80%")

        # G12 常见主板供电禁配检查
        is_am4_x3d = platform == "AM4" and cpu_sig.endswith("X3D")
        is_am5_high_vrm = platform == "AM5" and (cpu_sig.endswith("X3D") or cpu_sig in ("9700X", "9900X", "9950X"))
        if ("H610" in mb_up and is_high_power_intel) or \
           ("A520" in mb_up and is_am4_x3d) or \
           ("A620" in mb_up and is_am5_high_vrm):
            review_reasons.append(f"G12主板({mb_up})带{cpu_obj['model']}供电偏弱")

        # G13 内存通道未确认（2 根或 4 根均视为双通道）
        if extracted.get("memory_channels") not in (1, 2, 4):
            review_reasons.append("G13内存双通道未确认")

        # G16 自提城市限制
        g16_cities = params.get("g16Cities") or ["成都", "重庆"]
        if extracted.get("pickup_only"):
            city = str(extracted.get("pickup_city") or "未知城市")
            if not any(c in city for c in g16_cities):
                review_reasons.append(f"G16异地自提({city})")

        # E1 价格分 (70)
        price_score = 70 if P_eff <= T2 else (60 if P_eff <= T1 else 0)

        # E2 配置分 (20)
        if cpu_ev == "verified" and gpu_ev == "verified":
            mem_st_ok = extracted.get("memory_evidence") in ("verified", "corroborated") and extracted.get("storage_evidence") in ("verified", "corroborated")
            config_score = 20 if mem_st_ok else 15
        elif cpu_ev in ("verified", "corroborated") and gpu_ev in ("verified", "corroborated"):
            config_score = 12
        else:
            config_score = 8
            review_reasons.append("E2核心硬件仅文字声明无图证")

        # E3 完整度 (5)
        has_int = bool(extracted.get("has_internal_photo"))
        has_sys = bool(extracted.get("has_system_screenshot"))
        complete_score = 5 if (has_int and has_sys) else (3 if has_int else 2)
        missing_shots = extracted.get("missing_shots") or []
        complete_score = max(0, complete_score - min(2, len(missing_shots)))

        # E4 风险分 (5)
        minor_cnt = len(extracted.get("minor_risks") or []) + (1 if extracted.get("shipping_unknown") else 0)
        major_cnt = len(extracted.get("major_risks") or [])
        risk_score = 5 if minor_cnt == 0 else (3 if minor_cnt == 1 else (1 if minor_cnt == 2 else 0))
        if major_cnt >= 1:
            risk_score = min(risk_score, 2)
        if major_cnt >= 2:
            review_reasons.append("E4较重风险累计达2条")
        if D_total > 0:
            risk_score = min(risk_score, 4)

        ai_match = price_score + config_score + complete_score + risk_score

        # === 第 4 步：通道判定 ===
        if review_reasons or ai_match < 70:
            channel = "REVIEW"
        elif P_eff <= T2:
            channel = "PUSH_DEEP"
        else:
            channel = "PUSH"

        is_recommended = channel in ("PUSH_DEEP", "PUSH")

        # === 第 5 步：拼装单行 reason（100% 遵循推送正文写法） ===
        ship_txt = "包邮" if shipping == 0 and not extracted.get("shipping_unknown") else (f"运费{shipping}" if shipping > 0 else "运费不明")
        acc_str = f"+外设({acc_price})" if acc_price > 0 else ""
        neg_str = f" | 需整机总价谈{D_total}元后才达标，卖家不接受则放弃(依据:{neg_ev})" if D_total > 0 else ""
        risk_str = "、".join(review_reasons + risk_tags[:3]) or "无明显风险"
        if penalty_triggered:
            risk_str += "（已过base档复算）"
        miss_str = "、".join(missing_shots) if missing_shots else "无"

        reason = (
            f"[{channel}] 挂价{P0}({ship_txt}) / 谈后{P_eff}"
            f" | 估价清单: CPU({cpu_price})+显卡({gpu_price})+内存({mem_price})+硬盘({st_price})+其他({a5_price}){acc_str}=S({S})"
            f" | {cpu_obj['model']}+{gpu_obj['model']}+{mem_key}+{st_key}"
            f" | 捡漏线T1={T1} 高性价比线T2={T2}"
            f" | 比捡漏线T1低{T1 - P_eff}元"
            f"{neg_str}"
            f" | 主要风险: {risk_str}"
            f" | 待补: {miss_str}"
        )

        return {
            "prompt_version": base_ver,
            "decision_channel": channel,
            "is_recommended": is_recommended,
            "ai_match": ai_match,
            "score_breakdown": {"price": price_score, "config": config_score, "complete": complete_score, "risk": risk_score},
            "price_calc": {
                "S": S, "T1": T1, "T2": T2, "M": 0,
                "P0": P0, "D_total": D_total, "P_eff": P_eff,
                "negotiation_evidence": neg_ev,
            },
            "reason": reason,
            "risk_tags": risk_tags,
            "criteria_analysis": {
                "seller_type": extracted.get("seller_type") or {"status": "NEEDS_MANUAL_CHECK", "persona": "信息不足", "comment": "未提供卖家记录"},
                "cpu": {"model": cpu_obj["model"], "evidence": cpu_ev, "status": "PASS", "comment": f"精确命中A1白名单，上限¥{cpu_price}"},
                "gpu": {"model": gpu_obj["model"], "evidence": gpu_ev, "status": "PASS", "comment": f"精确命中A2白名单，上限¥{gpu_price}"},
                "memory": {"spec": mem_key, "evidence": extracted.get("memory_evidence", "text_only"), "status": "PASS", "comment": f"计价¥{mem_price}"},
                "storage": {"spec": st_key, "evidence": extracted.get("storage_evidence", "text_only"), "status": "PASS", "comment": f"计价¥{st_price}"},
                "price": {"status": channel, "comment": f"P_eff=¥{P_eff} vs T1=¥{T1}/T2=¥{T2}"},
            },
        }


# ==============================================================================
# 4. 本地自测：直接复现你遇到的 3 个经典翻车案例
# ==============================================================================
if __name__ == "__main__":
    import tempfile

    # 构造一份最小化测试用 prices.json（实际部署时直接指向 price_manager.html 导出的文件）
    sample_prices = {
        "params": {"version": "EagleEye-V7.5-DESKTOP", "t2Pct": 90, "t1Pct": 94, "dMax": 400, "dSmall": 200, "dUrgent": 300, "dUrgentNeg": 400, "dFallbackStrong": 100, "dFallbackWeak": 50, "g16Cities": ["成都", "重庆"]},
        "cpus": [
            {"model": "i5-13600KF", "price": 850, "platform": "LGA1700"},
            {"model": "i5-14600KF", "price": 1150, "platform": "LGA1700"},
            {"model": "7800X3D", "price": 1450, "platform": "AM5"},
            {"model": "5600X", "price": 650, "platform": "AM4"},
        ],
        "gpus": [
            {"model": "RTX 4060", "price": 2200, "psu": "450W"},
            {"model": "RTX 5060 Ti 8G", "price": 3200, "psu": "600W"},
            {"model": "RTX 5060 Ti 16G", "price": 4200, "psu": "650W"},
            {"model": "RX 6750 XT 12G", "price": 1850, "psu": "550W"},
        ],
        "storage": [{"key": "512G", "price": 320}, {"key": "1T", "price": 630}],
        "memory": [{"key": "DDR4 2x8G", "price": 480}, {"key": "DDR4 2x16G", "price": 950}],
        "bundleA5": {"low": 200, "base": 400, "high": 800, "capLowMax": 200, "capBaseMax": 400, "highPenaltyEnabled": True, "goldPsuBrands": ["海韵"], "junkPsuBrands": ["谷鑫"], "highElements": ["Z790"]},
        "motherboards": {"intel": [{"tier": "中档(B760 D4)", "price": 250, "models": ["华硕 TUF B760M-PLUS D4"]}], "am4": [], "am5": []},
        "accessories": {"cap": 600, "categories": []},
    }

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        json.dump(sample_prices, tmp, ensure_ascii=False)
        tmp_path = tmp.name

    try:
        engine = EagleEyeEngine(tmp_path)

        print("【测试 1】文案写“不带显卡，要显卡+3000”：")
        res1 = engine.evaluate(
            {"title": "自用13600KF主机", "desc": "这套不带显卡，要显卡+3000一起出", "price": 2600},
            {"is_complete_desktop": True, "gpu_included_in_listed_price": False, "extra_cost_for_gpu": 3000, "cpu_raw": "i5-13600KF", "gpu_raw": "RTX 4060"},
        )
        print(" ->", res1["decision_channel"], "|", res1["reason"])

        print("\n【测试 2】RX 6600 XT 试图浑水摸鱼：")
        res2 = engine.evaluate(
            {"title": "5600X+6600XT游戏主机", "desc": "整机包邮", "price": 3650},
            {"is_complete_desktop": True, "gpu_included_in_listed_price": True, "cpu_raw": "5600X", "cpu_evidence": "verified", "gpu_raw": "RX 6600 XT", "gpu_evidence": "verified"},
        )
        print(" ->", res2["decision_channel"], "|", res2["reason"])

        print("\n【测试 3】挂价 5500（S=5030, T1=4728），就算标了急出可议价也绝不允许讲 1000：")
        res3 = engine.evaluate(
            {"title": "13600KF+4060主机急出可议价", "desc": "急出可议价，1T+32G", "price": 5500},
            {"is_complete_desktop": True, "gpu_included_in_listed_price": True, "cpu_raw": "i5-13600KF", "cpu_evidence": "verified", "gpu_raw": "RTX 4060", "gpu_evidence": "verified", "memory_gen": "DDR4", "memory_total_gb": 32, "memory_channels": 2, "storage_gb": 1000, "motherboard_raw": "华硕 TUF B760M-PLUS D4", "negotiation_signal": "urgent_neg", "negotiation_evidence": "急出可议价"},
        )
        print(" ->", res3["decision_channel"], "|", res3["reason"])

        print("\n【测试 4】真实捡漏好机（13600KF+4060+1T+32G，挂价 4600）：")
        res4 = engine.evaluate(
            {"title": "自用13600KF+4060游戏主机", "desc": "个人自用包邮，32G内存1T固态", "price": 4600},
            {"is_complete_desktop": True, "gpu_included_in_listed_price": True, "cpu_raw": "i5-13600KF", "cpu_evidence": "verified", "gpu_raw": "RTX 4060", "gpu_evidence": "verified", "memory_gen": "DDR4", "memory_total_gb": 32, "memory_channels": 2, "memory_evidence": "verified", "storage_gb": 1000, "storage_evidence": "verified", "motherboard_raw": "华硕 TUF B760M-PLUS D4", "has_internal_photo": True, "has_system_screenshot": True, "negotiation_signal": "none"},
        )
        print(" ->", res4["decision_channel"], "|", res4["reason"])

        print("\n【测试 5】核心型号精确抽取回归测试（中文前缀 / Ryzen 全称 / 显卡花名省略 RTX）：")
        assert engine._match_cpu("AMD Ryzen 7 7800X3D 8-Core Processor 八核")["model"] == "7800X3D"
        assert engine._match_cpu("英特尔 酷睿 i5-14600KF 十四核")["model"] == "i5-14600KF"
        assert engine._match_gpu("微星 5060 Ti 万图师 OC PLUS", 8)["model"] == "RTX 5060 Ti 8G"
        assert engine._match_gpu("微星 5060 Ti 万图师 OC PLUS", 16)["model"] == "RTX 5060 Ti 16G"
        assert engine._match_cpu("5600") is None  # 严防 5600 误匹配 5600X
        print(" -> 全部通过！")
    finally:
        os.remove(tmp_path)