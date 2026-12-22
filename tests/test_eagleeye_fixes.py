import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.eagleeye_engine import (
    EagleEyeEngine,
    _extract_cpu_signature,
    _extract_gpu_signature,
    pre_filter_listing,
)
from src.services.item_analysis_dispatcher import ItemAnalysisDispatcher, ItemAnalysisJob


PRICES_PATH = str(ROOT / "prompts" / "prices.json")


class TestRealProductionPreFilterCases(unittest.TestCase):
    """基于 aixiao 与 machineinstabox 2,609 条真实日志脱敏提炼的前置拦截回归测试。"""

    def test_pre_filter_chinese_contiguous_blacklist_gpu_in_title_and_desc(self):
        cases = [
            # 标题连续中英文无空格
            ("5600X+6600XT游戏主机", "整机包邮", 3650),
            ("出3060主机自用", "成色不错", 3200),
            ("自用3070ti电脑急出", "包邮", 4200),
            ("GTX1660s吃鸡主机", "成色好", 2200),
            ("R5 7500F+RX6650XT电脑主机", "ddr5 32G内存", 4500),
            ("i5-13600KF电脑主机，技嘉3080显卡", "技嘉Z690主板", 6999),
            ("13400F+2060S海景房电脑主机", "2900出", 3000),
            ("华硕台式主机，i5-11400六核，华硕RX6600 8G显卡", "个人自用", 4200),
            ("联想台式电脑主机+显示器一套，RTX3050显卡", "32G内存", 3168),
            # 闲鱼标题 40 字截断、矿卡写在正文中的真实案例
            (
                "出一台自用台式电脑 高颜值白色海景房主机处理器：锐龙R7-5700x八核",
                "显卡：七彩虹RTX3070Ti 8G，16G内存，1T固态",
                3999,
            ),
            (
                "自用电脑整套出！今年5月份买的，主机+显示器+副屏+鼠标+键盘",
                "配置都在图里，主机是AMD R5 5600X六核+RX6600XT显卡，内存16G，固态512G",
                6600,
            ),
            (
                "配置：i5-14600KF十四核（超频5.7G），华硕PRIME Z690-P D4主板",
                "显卡RTX2080Super，32G内存，1T固态",
                4500,
            ),
            (
                "自己配的组装台机，不到半年，整机配置如图~ CPU：i5 14600KF 盒装",
                "显卡蓝宝石RX6600，16G内存，512G固态",
                5761,
            ),
        ]
        for title, desc, price in cases:
            with self.subTest(title=title[:30]):
                rej, gate, _ = pre_filter_listing(title, desc, price)
                self.assertTrue(rej, f"Expected pre-filter G15 reject for {title}")
                self.assertEqual(gate, "G15")

    def test_pre_filter_negated_whitelist_hint_still_blocks_mining_gpu(self):
        # 真实案例（machineinstabox REVIEW #3）：正文写“不是4060t，是3060”
        rej, gate, _ = pre_filter_listing(
            "台式主机，13代i5-13600KF，3060显卡，500固态",
            "配置以文字为准，不是4060t，是3060，性能很强",
            5000,
        )
        self.assertTrue(rej)
        self.assertEqual(gate, "G15")

    def test_pre_filter_incomplete_no_ram_and_no_gpu_traps(self):
        # 真实案例（aixiao 429 #2 & machineinstabox REVIEW #3）：无内存 / 不带内存残缺主机
        for title, desc, price in [
            ("99新白色海景房无内存电脑主机。Ultra 7 265K+影驰RTX 5070", "无内存条", 12000),
            ("台式主机，13代i5-13600KF，不带内存，RTX 4060显卡", "不带内存出", 4200),
            ("自用游戏主机", "整机不含内存条，其余全套", 3600),
        ]:
            with self.subTest(title=title[:30]):
                rej, gate, _ = pre_filter_listing(title, desc, price)
                self.assertTrue(rej)
                self.assertEqual(gate, "G01")

        # 真实案例（aixiao REVIEW #14）：9800X3D无卡主机 + 带显卡加价
        for title, desc, price in [
            (
                "9800X3D无卡主机 技嘉电竞雕B850M AORUS PRO 瓦尔基里B360GT带屏",
                "显卡技嘉1080ti小雕 带显卡+1200",
                6288,
            ),
            ("出无卡主机", "个人自用", 2500),
            ("主机无卡出", "不含显卡", 2500),
            ("13600KF整机", "去掉显卡出，要显卡+2200", 2500),
        ]:
            with self.subTest(title=title[:30]):
                rej, gate, _ = pre_filter_listing(title, desc, price)
                self.assertTrue(rej)
                self.assertEqual(gate, "G02")

    def test_pre_filter_zero_false_positives_on_clean_and_push_listings(self):
        clean_cases = [
            ("自用电脑只要3060元出", "整机包邮，i5-13400F+RTX4060", 3060),
            ("个人闲置台式机¥3080包邮", "自用主机，无暗病", 3080),
            ("13600KF+4060游戏主机", "玩黑神话流畅无卡顿，无显卡维修史，无内存故障", 4500),
            ("自用7800X3D主机", "全套无显卡暗病，正常使用", 5800),
            ("12400f电脑整机，小机箱，讯景7650gre8g雪狼显卡", "32内存，512固态硬盘，可刀", 3280),
            ("索泰星夜 RTX5060Ti 整机出", "鲁大师跑分一百多万，i5-12400F，32G，1T", 5050),
            ("自用一年游戏主机整套出｜蓝宝石6750GRE 10G + R5 5600", "打无畏契约/LOL", 3000),
            ("i5-12600KF+RX9060XT组装机电脑", "32G内存+1.86T固态，价格可小刀", 4950),
            ("几乎全新台式主机", "5700X+RX 9060 XT 16G，32G内存，1T固态，价格好聊", 6000),
            ("自用组装游戏电脑主机", "AMD锐龙5 5600+技嘉RTX4070 12G风魔，32G+1T", 4999),
        ]
        for title, desc, price in clean_cases:
            with self.subTest(title=title[:30]):
                rej, gate, reason = pre_filter_listing(title, desc, price)
                self.assertFalse(rej, f"False positive on clean listing: {title} -> {gate}: {reason}")


class TestEagleEyeSignaturesPricingAndGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = EagleEyeEngine(PRICES_PATH)

    def test_cpu_chinese_contiguous_and_bare_intel(self):
        self.assertEqual(_extract_cpu_signature("英特尔酷睿i5-14600KF十四核"), "I5-14600KF")
        self.assertEqual(_extract_cpu_signature("锐龙7800X3D八核"), "7800X3D")
        self.assertEqual(_extract_cpu_signature("13600KF"), "13600KF")

        self.assertEqual(self.engine._match_cpu("13600KF")["model"], "i5-13600KF")
        self.assertEqual(self.engine._match_cpu("14600KF")["model"], "i5-14600KF")
        self.assertEqual(self.engine._match_cpu("12400f")["model"], "i5-12400f")
        self.assertEqual(self.engine._match_cpu("13490F")["model"], "i5-13490F")
        self.assertEqual(self.engine._match_cpu("英特尔酷睿i5-14600KF十四核")["model"], "i5-14600KF")
        self.assertEqual(self.engine._match_cpu("锐龙7800X3D八核")["model"], "7800X3D")
        # 严防跨型号近似
        self.assertEqual(self.engine._match_cpu("13600K")["model"], "i5-13600K")
        self.assertIsNone(self.engine._match_cpu("5800X"))

    def test_gpu_chinese_contiguous_and_compact_vram(self):
        self.assertEqual(_extract_gpu_signature("影驰4060ti星曜"), ("", "4060", "TI", ""))
        self.assertEqual(_extract_gpu_signature("微星5060Ti8G万图师"), ("", "5060", "TI", "8G"))
        self.assertEqual(_extract_gpu_signature("蓝宝石RX7900XTX24G超白金"), ("RX", "7900", "XTX", "24G"))
        self.assertEqual(_extract_gpu_signature("讯景7650gre8g雪狼"), ("", "7650", "GRE", "8G"))

        self.assertEqual(self.engine._match_gpu("影驰4060ti星曜", 8)["model"], "RTX 4060 Ti")
        self.assertEqual(self.engine._match_gpu("微星5060Ti8G万图师", None)["model"], "RTX 5060 Ti 8G")
        self.assertEqual(self.engine._match_gpu("微星5060Ti16G万图师", None)["model"], "RTX 5060 Ti 16G")
        self.assertEqual(self.engine._match_gpu("蓝宝石RX7900XTX24G超白金", None)["model"], "RX 7900 XTX 24G")
        self.assertEqual(self.engine._match_gpu("讯景7650gre8g雪狼", 8)["model"], "rx7650GRE 8G")

    def test_am5_memory_defaults_to_ddr5_and_4_sticks_supported(self):
        key, price = self.engine._match_memory(None, 32, 2, platform="AM5")
        self.assertEqual(key, "DDR5 2x16G")
        self.assertEqual(price, 2200)

        key4, price4 = self.engine._match_memory("DDR4", 32, 4, platform="LGA1700")
        self.assertEqual(key4, "DDR4 2x16G")
        self.assertEqual(price4, 900)

        # 4 根内存正常走双通道，不应触发 G13 降级 REVIEW
        res = self.engine.evaluate(
            {"title": "自用13600KF+4060游戏主机", "desc": "个人自用包邮，32G内存1T固态", "price": 4300},
            {
                "is_complete_desktop": True,
                "gpu_included_in_listed_price": True,
                "cpu_raw": "13600KF",
                "cpu_evidence": "verified",
                "gpu_raw": "影驰4060星曜",
                "gpu_evidence": "verified",
                "memory_gen": "DDR4",
                "memory_total_gb": 32,
                "memory_channels": 4,
                "memory_evidence": "verified",
                "storage_gb": 1000,
                "storage_evidence": "verified",
                "motherboard_raw": "华硕 TUF B760M-PLUS D4",
                "has_internal_photo": True,
                "has_system_screenshot": True,
                "negotiation_signal": "none",
            },
        )
        self.assertIn(res["decision_channel"], ("PUSH", "PUSH_DEEP"))
        self.assertTrue(res["is_recommended"])
        self.assertNotIn("G13", res["reason"])

    def test_real_push_and_review_scenarios(self):
        # 真实 PUSH_DEEP：12400f + rx7650GRE 8G + 32G + 512G，挂价 3280 可小刀
        res_push = self.engine.evaluate(
            {"title": "12400f电脑整机，讯景7650gre8g雪狼显卡", "desc": "32内存，512固态，可刀", "price": 3280},
            {
                "is_complete_desktop": True,
                "gpu_included_in_listed_price": True,
                "cpu_raw": "12400f",
                "cpu_evidence": "verified",
                "gpu_raw": "讯景7650gre8g雪狼",
                "gpu_vram_gb": 8,
                "gpu_evidence": "verified",
                "memory_gen": "DDR4",
                "memory_total_gb": 32,
                "memory_channels": 2,
                "memory_evidence": "verified",
                "storage_gb": 512,
                "storage_evidence": "verified",
                "motherboard_raw": "H610",
                "has_internal_photo": True,
                "has_system_screenshot": True,
                "negotiation_signal": "small",
                "negotiation_evidence": "可刀",
            },
        )
        self.assertEqual(res_push["decision_channel"], "PUSH_DEEP")
        self.assertTrue(res_push["is_recommended"])
        self.assertEqual(res_push["price_calc"]["S"], 500 + 1650 + 900 + 280 + 200)
        self.assertEqual(res_push["price_calc"]["P_eff"], 3080)

        # 真实 REVIEW（G16 异地自提）：i5-14600KF + RTX 4060 Ti + DDR5 32G + 2T，河北自提
        res_review = self.engine.evaluate(
            {"title": "自用游戏电脑主机", "desc": "i5-14600KF+RTX 4060 Ti，32G D5+2T，可小刀，河北自提", "price": 5500},
            {
                "is_complete_desktop": True,
                "gpu_included_in_listed_price": True,
                "cpu_raw": "i5-14600KF",
                "cpu_evidence": "verified",
                "gpu_raw": "RTX 4060 Ti",
                "gpu_vram_gb": 8,
                "gpu_evidence": "verified",
                "memory_gen": "DDR5",
                "memory_total_gb": 32,
                "memory_channels": 2,
                "memory_evidence": "verified",
                "storage_gb": 2000,
                "storage_evidence": "verified",
                "pickup_only": True,
                "pickup_city": "河北",
                "has_internal_photo": True,
                "has_system_screenshot": True,
                "negotiation_signal": "small",
                "negotiation_evidence": "可小刀",
            },
        )
        self.assertEqual(res_review["decision_channel"], "REVIEW")
        self.assertFalse(res_review["is_recommended"])
        self.assertIn("G16异地自提(河北)", res_review["reason"])

    def test_accessories_tiered_pricing_and_no_cross_category_leak(self):
        # 普通/未明型号显示器 -> 保守按最低档 50（不再误给 150）
        self.assertEqual(self.engine._calc_accessories(True, ["普通22寸办公显示器"]), 50)
        self.assertEqual(self.engine._calc_accessories(True, ["显示器一台"]), 50)
        # 真实案例 HKC G24H3 144Hz+ 非一线品牌电竞屏 -> 入门电竞屏 140
        self.assertEqual(self.engine._calc_accessories(True, ["HKC G24H3 24寸180Hz显示器"]), 140)
        # 一线品牌电竞屏 -> 150
        self.assertEqual(self.engine._calc_accessories(True, ["华硕27寸144Hz显示器"]), 150)
        # 罗技鼠标不应串扰触发罗技键盘（仅计 20，不计 60）
        self.assertEqual(self.engine._calc_accessories(True, ["罗技鼠标"]), 20)
        self.assertEqual(self.engine._calc_accessories(True, ["罗技G102鼠标"]), 40)
        # 文案明确“不含显示器”时强制剔除显示器
        self.assertEqual(
            self.engine._calc_accessories(True, ["华硕27寸显示器", "罗技G102鼠标"], listing_text="单主机不含显示器送鼠标"),
            40,
        )

    def test_a5_high_water_cooler_brands_and_psu_scope(self):
        # 瓦尔基里水冷（未写“水冷”二字）+ 海韵金牌 + Z790 -> high
        tier, _ = self.engine._determine_a5("华硕 ROG STRIX Z790-A", "海韵750W", "瓦尔基里E360", "LGA1700")
        self.assertEqual(tier, "high")

        # 安钛克风冷不应在电源未知时误判为金牌电源
        tier2, _ = self.engine._determine_a5("华硕 PRIME H610M-K", "未知600W", "安钛克风冷", "LGA1700")
        self.assertEqual(tier2, "low")

    def test_g05_additional_chipset_conflicts(self):
        res_am5 = self.engine.evaluate(
            {"title": "7800X3D主机", "desc": "包邮", "price": 4500},
            {
                "is_complete_desktop": True,
                "gpu_included_in_listed_price": True,
                "cpu_raw": "7800X3D",
                "cpu_evidence": "verified",
                "gpu_raw": "RTX 4060",
                "gpu_evidence": "verified",
                "motherboard_raw": "华硕 ROG X570-E",
            },
        )
        self.assertEqual(res_am5["decision_channel"], "REJECT")
        self.assertIn("G05", res_am5["reason"])

        res_intel = self.engine.evaluate(
            {"title": "13600KF主机", "desc": "包邮", "price": 4500},
            {
                "is_complete_desktop": True,
                "gpu_included_in_listed_price": True,
                "cpu_raw": "i5-13600KF",
                "cpu_evidence": "verified",
                "gpu_raw": "RTX 4060",
                "gpu_evidence": "verified",
                "motherboard_raw": "华硕 TUF B850M-PLUS",
            },
        )
        self.assertEqual(res_intel["decision_channel"], "REJECT")
        self.assertIn("G05", res_intel["reason"])


class TestDispatcherAndRouteGuards(unittest.TestCase):
    def test_pre_filter_skips_seller_loader_and_image_downloader(self):
        calls = []

        async def seller_loader(seller_id):
            calls.append(("seller_loader", seller_id))
            return {"卖家昵称": "test"}

        async def image_downloader(item_id, urls, task_name):
            calls.append(("image_downloader", item_id))
            return []

        async def ai_analyzer(record, images, prompt):
            calls.append(("ai_analyzer",))
            return {"is_recommended": False, "reason": "ai"}

        async def notifier(item_data, reason):
            calls.append(("notifier",))

        saved_records = []

        async def saver(record, keyword):
            saved_records.append(record)
            return True

        def pre_filter(record, prompt):
            calls.append(("pre_filter",))
            return {"is_recommended": False, "decision_channel": "REJECT", "reason": "blocked"}

        dispatcher = ItemAnalysisDispatcher(
            concurrency=2,
            skip_ai_analysis=False,
            seller_loader=seller_loader,
            image_downloader=image_downloader,
            ai_analyzer=ai_analyzer,
            pre_filter=pre_filter,
            notifier=notifier,
            saver=saver,
        )

        job = ItemAnalysisJob(
            keyword="电脑主机",
            task_name="desktop",
            decision_mode="ai",
            analyze_images=True,
            prompt_text="prompt",
            keyword_rules=(),
            final_record={"商品信息": {"商品ID": "123", "商品标题": "无卡主机", "当前售价": "2000"}},
            seller_id="seller-1",
            zhima_credit_text="极好",
            registration_duration_text="5年",
        )

        async def run():
            dispatcher.submit(job)
            await dispatcher.join()

        asyncio.run(run())

        self.assertEqual(calls, [("pre_filter",)])
        self.assertEqual(len(saved_records), 1)
        self.assertEqual(saved_records[0]["卖家信息"]["卖家芝麻信用"], "极好")
        self.assertEqual(saved_records[0]["ai_analysis"]["decision_channel"], "REJECT")
        self.assertEqual(saved_records[0]["ai_analysis"]["analysis_source"], "ai")

    def test_prompt_route_blocks_non_txt_and_traversal(self):
        try:
            from fastapi import HTTPException
            from src.api.routes.prompts import _safe_prompt_path
        except ImportError:
            self.skipTest("fastapi not installed in test interpreter")

        for bad_name in ("prices.json", "price_manager.html", "../config.json", "..\\src\\app.py"):
            with self.subTest(filename=bad_name):
                with self.assertRaises(HTTPException) as ctx:
                    _safe_prompt_path(bad_name)
                self.assertEqual(ctx.exception.status_code, 400)

        valid_path = _safe_prompt_path("base_prompt.txt")
        self.assertEqual(valid_path.name, "base_prompt.txt")

    def test_scraper_hardening_defaults_and_list_page_pre_filter(self):
        try:
            from src.scraper import (
                _default_context_options,
                _get_ai_analysis_concurrency,
                _try_list_page_pre_filter,
                build_chromium_launch_args,
            )
        except ImportError:
            self.skipTest("playwright/scraper deps not installed in test interpreter")

        args = build_chromium_launch_args("/tmp/crashpad")
        self.assertIn("--disable-blink-features=AutomationControlled", args)
        self.assertNotIn("--disable-web-security", args)

        ctx = _default_context_options()
        self.assertFalse(ctx["is_mobile"])
        self.assertFalse(ctx["has_touch"])
        self.assertIn("Windows NT", ctx["user_agent"])
        self.assertNotIn("geolocation", ctx)

        self.assertEqual(_get_ai_analysis_concurrency({}), 1)

        with mock.patch.dict(os.environ, {"EAGLEEYE_PRICES_FILE": PRICES_PATH}):
            blocked = _try_list_page_pre_filter(
                decision_mode="ai",
                skip_ai_analysis=False,
                prompt_text="prompt",
                record={"商品信息": {"商品标题": "5600X+6600XT游戏主机", "当前售价": "¥3650"}},
            )
            self.assertIsNotNone(blocked)
            self.assertEqual(blocked["decision_channel"], "REJECT")
            self.assertEqual(blocked["analysis_source"], "ai")
            self.assertIn("G15", blocked["reason"])

            passed = _try_list_page_pre_filter(
                decision_mode="ai",
                skip_ai_analysis=False,
                prompt_text="prompt",
                record={"商品信息": {"商品标题": "13600KF+RTX4060整机", "当前售价": "¥4500"}},
            )
            self.assertIsNone(passed)

    def test_ai_settings_test_uses_numeric_timeout_compatible_with_httpx2(self):
        try:
            from src.api.routes import settings as settings_route
        except ImportError:
            self.skipTest("fastapi/settings route deps not installed in test interpreter")

        captured = {}

        class FakeOpenAI:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def close(self):
                captured["closed"] = True

        with mock.patch("openai.OpenAI", FakeOpenAI), \
             mock.patch.object(settings_route, "create_ai_response_sync", return_value=object()), \
             mock.patch.object(settings_route, "extract_ai_response_content", return_value="OK"):
            result = asyncio.run(
                settings_route.test_ai_settings(
                    {
                        "OPENAI_API_KEY": "sk-test",
                        "OPENAI_BASE_URL": "https://example.com/v1",
                        "OPENAI_MODEL_NAME": "gpt-test",
                    }
                )
            )

        self.assertTrue(result["success"])
        self.assertIsInstance(captured["timeout"], (int, float))
        self.assertEqual(captured["timeout"], 30.0)
        self.assertTrue(captured.get("closed"))


class TestCamoucatBrowserEngine(unittest.TestCase):
    def test_resolve_engine_window_and_proxy_parsing(self):
        from src.browser_engine import (
            parse_proxy_for_playwright,
            parse_window_size,
            resolve_browser_engine,
        )

        with mock.patch.dict(os.environ, {"BROWSER_ENGINE": "chromium"}, clear=False):
            self.assertEqual(resolve_browser_engine(), "chromium")
            self.assertEqual(resolve_browser_engine({"browser_engine": "camoucat"}), "camoucat")
            self.assertEqual(resolve_browser_engine({"browser_engine": "camoufox"}), "camoucat")

        with mock.patch.dict(os.environ, {"BROWSER_ENGINE": "camoucat"}, clear=False):
            self.assertEqual(resolve_browser_engine(), "camoucat")

        self.assertEqual(parse_window_size("1920x1080"), (1920, 1080))
        self.assertEqual(parse_window_size("1440×900"), (1440, 900))
        self.assertEqual(parse_window_size("bad"), (1920, 1080))

        self.assertEqual(
            parse_proxy_for_playwright("http://100.100.132.81:18888"),
            {"server": "http://100.100.132.81:18888"},
        )
        self.assertEqual(
            parse_proxy_for_playwright("http://alice:p%40ss@100.100.132.81:18888"),
            {
                "server": "http://100.100.132.81:18888",
                "username": "alice",
                "password": "p@ss",
            },
        )
        self.assertIsNone(parse_proxy_for_playwright(""))

    def test_profile_paths_identity_persistence_and_cookie_sync(self):
        from src.browser_engine import (
            _load_or_create_camoucat_identity,
            resolve_camoucat_profile_paths,
            sanitize_cookies_for_firefox,
            sync_cookies_if_needed,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            state_dir = os.path.join(tmp_dir, "state")
            os.makedirs(state_dir, exist_ok=True)
            state_file = os.path.join(state_dir, "aiaiai.json")
            snapshot = {
                "env": {"userAgent": "Chrome/131"},
                "headers": {"sec-ch-ua": '"Chromium";v="131"'},
                "cookies": [
                    {
                        "name": "_m_h5_tk",
                        "value": "abc_123",
                        "domain": ".goofish.com",
                        "path": "/",
                        "secure": False,
                        "sameSite": "no_restriction",
                    }
                ],
            }
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            with mock.patch.dict(os.environ, {"ACCOUNT_STATE_DIR": state_dir}, clear=False):
                paths = resolve_camoucat_profile_paths(state_file)
            self.assertEqual(paths["account_dir"].name, "aiaiai")
            self.assertEqual(paths["user_data_dir"].name, "firefox_profile")

            # Verify cookies sanitize sameSite=no_restriction with secure=False -> Lax
            cleaned = sanitize_cookies_for_firefox(snapshot["cookies"])
            self.assertEqual(len(cleaned), 1)
            self.assertEqual(cleaned[0]["sameSite"], "Lax")

            # Verify fixed identity persists across calls and ignores subsequent generator changes
            call_count = {"n": 0}

            def fake_launch_options(**kwargs):
                call_count["n"] += 1
                cfg = {
                    "navigator.userAgent": f"Firefox-Fake-{call_count['n']}",
                    "webGl:renderer": "ANGLE (NVIDIA GeForce RTX 3060)",
                }
                return {"env": {"CAMOU_CONFIG_1": json.dumps(cfg)}}

            id1 = _load_or_create_camoucat_identity(
                paths["identity_file"],
                os_name="windows",
                locale="zh-CN",
                timezone="Asia/Shanghai",
                window=(1920, 1080),
                launch_options_fn=fake_launch_options,
            )
            id2 = _load_or_create_camoucat_identity(
                paths["identity_file"],
                os_name="windows",
                locale="zh-CN",
                timezone="Asia/Shanghai",
                window=(1920, 1080),
                launch_options_fn=fake_launch_options,
            )
            self.assertEqual(call_count["n"], 1)
            self.assertEqual(id1["config"]["navigator.userAgent"], "Firefox-Fake-1")
            self.assertEqual(id2["config"]["navigator.userAgent"], "Firefox-Fake-1")
            self.assertEqual(id2["config"]["timezone"], "Asia/Shanghai")

            # Verify cookie sync runs once for same mtime and re-runs when state_file updates
            added_batches = []

            class FakeContext:
                async def add_cookies(self, cookies):
                    added_batches.append(cookies)

            ctx = FakeContext()
            synced1 = asyncio.run(
                sync_cookies_if_needed(
                    ctx,
                    state_file=state_file,
                    snapshot_data=snapshot,
                    cookie_sync_file=paths["cookie_sync_file"],
                )
            )
            synced2 = asyncio.run(
                sync_cookies_if_needed(
                    ctx,
                    state_file=state_file,
                    snapshot_data=snapshot,
                    cookie_sync_file=paths["cookie_sync_file"],
                )
            )
            self.assertTrue(synced1)
            self.assertFalse(synced2)
            self.assertEqual(len(added_batches), 1)

            # Touch mtime to simulate user uploading a fresh state file
            new_mtime = os.path.getmtime(state_file) + 10
            os.utime(state_file, (new_mtime, new_mtime))
            synced3 = asyncio.run(
                sync_cookies_if_needed(
                    ctx,
                    state_file=state_file,
                    snapshot_data=snapshot,
                    cookie_sync_file=paths["cookie_sync_file"],
                )
            )
            self.assertTrue(synced3)
            self.assertEqual(len(added_batches), 2)

    def test_cookie_sync_zero_imported_and_identity_locale_consistency_and_debug_pause(self):
        import io
        from src.browser_engine import (
            _load_or_create_camoucat_identity,
            _maybe_wait_for_debug_pause,
            sync_cookies_if_needed,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            state_file = os.path.join(tmp_dir, "acc.json")
            sync_file = Path(tmp_dir) / "cookie_sync.json"
            id_file = Path(tmp_dir) / "identity.json"
            snapshot = {
                "cookies": [
                    {"name": "t", "value": "1", "domain": ".goofish.com", "path": "/"}
                ]
            }
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            class FailingContext:
                async def add_cookies(self, cookies):
                    raise RuntimeError("rejected")

            # When all cookies fail to import (0 imported), must return False and NOT write sync marker
            ok = asyncio.run(
                sync_cookies_if_needed(
                    FailingContext(),
                    state_file=state_file,
                    snapshot_data=snapshot,
                    cookie_sync_file=sync_file,
                )
            )
            self.assertFalse(ok)
            self.assertFalse(sync_file.exists())

            # Saved identity locale must stay consistent with config locale:language / locale:region
            _load_or_create_camoucat_identity(
                id_file,
                os_name="windows",
                locale="zh-CN",
                timezone="Asia/Shanghai",
                window=(1920, 1080),
            )
            reloaded = _load_or_create_camoucat_identity(
                id_file,
                os_name="linux",
                locale="en-US",
                timezone="Asia/Tokyo",
                window=(1280, 720),
            )
            self.assertEqual(reloaded["locale"], "zh-CN")
            self.assertEqual(reloaded["config"]["locale:language"], "zh")
            self.assertEqual(reloaded["config"]["locale:region"], "CN")
            self.assertEqual(reloaded["config"]["timezone"], "Asia/Tokyo")

        # Non-interactive stdin must NOT raise EOFError on debug_pause=True
        fake_stdin = io.StringIO("")
        with mock.patch.object(sys, "stdin", fake_stdin):
            _maybe_wait_for_debug_pause(True)


if __name__ == "__main__":
    unittest.main()
