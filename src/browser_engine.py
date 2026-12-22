"""
双引擎浏览器启动器（Chromium / Camoucat）。

设计目标：
1. 默认 `BROWSER_ENGINE=chromium`，保持与原有 Playwright Chromium 链路 100% 兼容。
2. 当 `BROWSER_ENGINE=camoucat`（或 `camoufox`）时：
   - 按账号在挂载的 `state/profiles/<account>/` 目录下维护持久化 Firefox Profile；
   - 首次启动生成并持久化一份固定身份配置 `identity.json`（固定 OS/语言/时区/分辨率与核心指纹），后续重启复用同一身份；
   - 使用文件锁防止同一账号的持久化 Profile 并发冲突；
   - 跳过 Chrome 增强快照中的 `env`/`headers` 覆盖，仅在首次初始化或 `state_file` 更新时同步 Cookie；
   - 代理按 Playwright 格式透传，Linux 容器内自动配合 1920x1080 虚拟显示与软件 WebGL 渲染。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional
from urllib.parse import unquote, urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None


DEFAULT_CAMOUCAT_OS = "windows"
DEFAULT_CAMOUCAT_LOCALE = "zh-CN"
DEFAULT_CAMOUCAT_TIMEZONE = "Asia/Shanghai"
DEFAULT_CAMOUCAT_WINDOW = (1920, 1080)


def resolve_browser_engine(task_config: Optional[dict] = None) -> str:
    """解析当前任务使用的浏览器引擎：chromium（默认）或 camoucat。"""
    raw = None
    if isinstance(task_config, dict):
        raw = task_config.get("browser_engine")
    if not raw:
        raw = os.getenv("BROWSER_ENGINE", "chromium")
    engine = str(raw or "chromium").strip().lower()
    if engine in ("camoucat", "camoufox"):
        return "camoucat"
    return "chromium"


def parse_window_size(raw: Optional[str] = None) -> tuple[int, int]:
    """解析类似 '1920x1080' 或 '1920,1080' 的窗口尺寸。"""
    text = str(raw or os.getenv("CAMOUCAT_WINDOW", "1920x1080")).strip().lower()
    m = re.match(r"^\s*(\d{3,4})\s*[xX×,]\s*(\d{3,4})\s*$", text)
    if not m:
        return DEFAULT_CAMOUCAT_WINDOW
    w, h = int(m.group(1)), int(m.group(2))
    if w < 800 or h < 600:
        return DEFAULT_CAMOUCAT_WINDOW
    return w, h


def parse_proxy_for_playwright(proxy_server: Optional[str]) -> Optional[dict[str, str]]:
    """将代理 URL 解析为 Playwright / Camoucat 兼容的 proxy 字典（支持带账密代理）。"""
    if not proxy_server or not str(proxy_server).strip():
        return None
    raw = str(proxy_server).strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    if not parsed.hostname:
        return {"server": raw}
    port_part = f":{parsed.port}" if parsed.port else ""
    server = f"{parsed.scheme}://{parsed.hostname}{port_part}"
    result: dict[str, str] = {"server": server}
    if parsed.username is not None:
        result["username"] = unquote(parsed.username)
    if parsed.password is not None:
        result["password"] = unquote(parsed.password)
    return result


def resolve_camoucat_profile_paths(
    state_file: str,
    profiles_root: Optional[str] = None,
) -> dict[str, Path]:
    """按账号状态文件路径映射挂载在 state/ 下的持久化 Profile 与固定身份路径。"""
    state_dir = os.getenv("ACCOUNT_STATE_DIR", "state").strip().strip('"').strip("'") or "state"
    root = Path(
        profiles_root
        or os.getenv("CAMOUCAT_PROFILES_DIR", "").strip()
        or os.path.join(state_dir, "profiles")
    )
    stem = Path(state_file).stem if state_file else "default"
    if stem == "xianyu_state":
        stem = "default"
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", stem).strip("._-") or "default"
    account_dir = root / slug
    return {
        "account_dir": account_dir,
        "user_data_dir": account_dir / "firefox_profile",
        "identity_file": account_dir / "identity.json",
        "cookie_sync_file": account_dir / "cookie_sync.json",
        "lock_file": account_dir / ".profile.lock",
    }


def sanitize_cookies_for_firefox(raw_cookies: Any) -> list[dict[str, Any]]:
    """将 Chrome/Playwright storage_state 中的 cookies 清洗为 Firefox 兼容结构。"""
    if not isinstance(raw_cookies, list):
        return []
    same_site_map = {
        "strict": "Strict",
        "lax": "Lax",
        "none": "None",
        "no_restriction": "None",
    }
    cleaned: list[dict[str, Any]] = []
    for item in raw_cookies:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        domain = item.get("domain")
        url = item.get("url")
        if not name or value is None or (not domain and not url):
            continue
        cookie: dict[str, Any] = {
            "name": str(name),
            "value": str(value),
        }
        if domain:
            cookie["domain"] = str(domain)
            cookie["path"] = str(item.get("path") or "/")
        else:
            cookie["url"] = str(url)
        expires = item.get("expires")
        if expires is None:
            expires = item.get("expirationDate")
        if isinstance(expires, (int, float)) and expires > 0:
            cookie["expires"] = float(expires)
        if "httpOnly" in item:
            cookie["httpOnly"] = bool(item["httpOnly"])
        if "secure" in item:
            cookie["secure"] = bool(item["secure"])
        raw_ss = item.get("sameSite")
        if isinstance(raw_ss, str) and raw_ss.strip().lower() in same_site_map:
            mapped_ss = same_site_map[raw_ss.strip().lower()]
            if mapped_ss == "None" and not cookie.get("secure"):
                mapped_ss = "Lax"
            cookie["sameSite"] = mapped_ss
        cleaned.append(cookie)
    return cleaned


def _extract_cookies_from_snapshot(snapshot_data: Any) -> list[dict[str, Any]]:
    if isinstance(snapshot_data, dict):
        return sanitize_cookies_for_firefox(snapshot_data.get("cookies", []))
    if isinstance(snapshot_data, list):
        return sanitize_cookies_for_firefox(snapshot_data)
    return []


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _load_or_create_camoucat_identity(
    identity_file: Path,
    *,
    os_name: str,
    locale: str,
    timezone: str,
    window: tuple[int, int],
    launch_options_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    为每个账号固定保存一份 Camoucat 身份配置（identity.json）。
    首次运行时调用 Camoucat 的 launch_options 提取初始指纹并落盘；后续运行始终复用同一份身份。
    """
    w, h = window
    if identity_file.exists():
        try:
            saved = json.loads(identity_file.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and isinstance(saved.get("config"), dict):
                saved_os = saved.get("os") or os_name
                saved_locale = saved.get("locale") or locale
                saved_window = tuple(saved.get("window") or (w, h))
                if (saved_os, saved_locale, saved_window) != (os_name, locale, (w, h)):
                    print(
                        f"[Camoucat] 账号固定身份已锁定 ({saved_os}, {saved_locale}, {saved_window[0]}x{saved_window[1]})，"
                        f"忽略新环境配置 ({os_name}, {locale}, {w}x{h})；如需重置请删除 {identity_file}"
                    )
                cfg = dict(saved["config"])
                cfg["timezone"] = timezone
                cfg["locale:language"] = saved_locale.split("-")[0]
                if "-" in saved_locale:
                    cfg["locale:region"] = saved_locale.split("-", 1)[1]
                return {
                    "os": saved_os,
                    "locale": saved_locale,
                    "timezone": timezone,
                    "window": saved_window,
                    "config": cfg,
                }
        except Exception as exc:
            print(f"警告：读取固定身份文件 {identity_file} 失败，将重新生成: {exc}")

    merged_config: dict[str, Any] = {}
    if launch_options_fn is not None:
        try:
            probe_kwargs: dict[str, Any] = {
                "os": os_name,
                "locale": locale,
                "window": (w, h),
                "headless": True,
                "config": {"timezone": timezone},
                "i_know_what_im_doing": True,
            }
            sig = inspect.signature(launch_options_fn)
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                probe_kwargs = {k: v for k, v in probe_kwargs.items() if k in sig.parameters}
            opts = launch_options_fn(**probe_kwargs)
            env_map = opts.get("env") if isinstance(opts, dict) else None
            if isinstance(env_map, dict):
                # Camoucat/Camoufox 将最终确定下来的指纹 JSON 分片存放在 CAMOU_CONFIG_1, CAMOU_CONFIG_2...
                chunks = sorted(
                    ((k, v) for k, v in env_map.items() if re.match(r"^CAMOU_CONFIG_\d+$", str(k))),
                    key=lambda kv: int(str(kv[0]).rsplit("_", 1)[1]),
                )
                if chunks:
                    raw_cfg = "".join(str(v) for _, v in chunks)
                    parsed_cfg = json.loads(raw_cfg)
                    if isinstance(parsed_cfg, dict):
                        merged_config = parsed_cfg
        except Exception as exc:
            print(f"[Camoucat] 预生成固定指纹时回退到基础固定配置: {exc}")

    merged_config["timezone"] = timezone
    merged_config.setdefault("screen.width", w)
    merged_config.setdefault("screen.height", h)
    merged_config.setdefault("screen.availWidth", w)
    merged_config.setdefault("screen.availHeight", max(600, h - 40))
    merged_config.setdefault("window.outerWidth", w)
    merged_config.setdefault("window.outerHeight", h)
    merged_config.setdefault("locale:language", locale.split("-")[0])
    if "-" in locale:
        merged_config.setdefault("locale:region", locale.split("-", 1)[1])

    identity = {
        "os": os_name,
        "locale": locale,
        "timezone": timezone,
        "window": [w, h],
        "config": merged_config,
    }
    _atomic_write_json(identity_file, identity)
    print(f"[Camoucat] 已为账号生成并锁定固定身份: {identity_file}")
    return {
        "os": os_name,
        "locale": locale,
        "timezone": timezone,
        "window": (w, h),
        "config": merged_config,
    }


async def sync_cookies_if_needed(
    context: Any,
    *,
    state_file: str,
    snapshot_data: Any,
    cookie_sync_file: Path,
) -> bool:
    """
    仅在首次初始化持久化 Profile 或 state_file 更新（mtime 变化）时同步 Cookie，
    避免每次启动用旧快照覆盖 Profile 中已自动刷新的实时 Cookie。
    """
    if not state_file or not os.path.exists(state_file):
        return False
    current_mtime = os.path.getmtime(state_file)
    last_mtime = None
    if cookie_sync_file.exists():
        try:
            meta = json.loads(cookie_sync_file.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("state_file") == os.path.abspath(state_file):
                last_mtime = meta.get("mtime")
        except Exception:
            last_mtime = None

    if last_mtime is not None and abs(float(last_mtime) - float(current_mtime)) < 1e-6:
        return False

    cookies = _extract_cookies_from_snapshot(snapshot_data)
    if not cookies:
        return False

    imported = 0
    try:
        await context.add_cookies(cookies)
        imported = len(cookies)
    except Exception as exc:
        print(f"[Camoucat] 批量导入 Cookie 出现部分不兼容，改用逐条导入: {exc}")
        for cookie in cookies:
            try:
                await context.add_cookies([cookie])
                imported += 1
            except Exception:
                continue
        print(f"[Camoucat] 逐条导入 Cookie 完成: {imported}/{len(cookies)}")
    else:
        print(f"[Camoucat] 已从 {state_file} 同步 {imported} 条 Cookie 到持久化 Profile")

    if imported <= 0:
        print(f"[Camoucat] 警告：未能导入任何 Cookie（0/{len(cookies)}），本次不记录同步标记。")
        return False

    _atomic_write_json(
        cookie_sync_file,
        {
            "state_file": os.path.abspath(state_file),
            "mtime": current_mtime,
            "cookie_count": imported,
        },
    )
    return True


def _configure_docker_cache_home() -> None:
    """在容器内选择未被挂载覆盖的 Camoucat 缓存目录：优先 /app/data/cache，若未下载且存在预置缓存则回退 /opt/camoucat-cache。"""
    if os.getenv("RUNNING_IN_DOCKER", "").lower() != "true":
        return
    current = os.getenv("XDG_CACHE_HOME", "").strip()
    if current and current != "/app/data/cache":
        return

    data_cache = Path("/app/data/cache")
    baked_cache = Path("/opt/camoucat-cache")
    has_data_cache = any((data_cache / pkg).exists() for pkg in ("camoucat", "camoufox"))
    has_baked_cache = any((baked_cache / pkg).exists() for pkg in ("camoucat", "camoufox"))
    if not has_data_cache and has_baked_cache:
        os.environ["XDG_CACHE_HOME"] = str(baked_cache)
        return
    if os.path.isdir("/app/data"):
        os.environ["XDG_CACHE_HOME"] = str(data_cache)
        data_cache.mkdir(parents=True, exist_ok=True)


def _import_camoucat():
    """优先导入 camoucat，向下兼容 camoufox 包名。"""
    _configure_docker_cache_home()
    try:
        from camoucat.async_api import AsyncCamoucat as async_cls
        from camoucat import utils as mod_utils

        virt_cls = None
        try:
            from camoucat.virtdisplay import VirtualDisplay as virt_cls
        except Exception:
            virt_cls = None
        return async_cls, getattr(mod_utils, "launch_options", None), virt_cls, "camoucat"
    except ImportError:
        pass

    try:
        from camoufox.async_api import AsyncCamoufox as async_cls
        from camoufox import utils as mod_utils

        virt_cls = None
        try:
            from camoufox.virtdisplay import VirtualDisplay as virt_cls
        except Exception:
            virt_cls = None
        return async_cls, getattr(mod_utils, "launch_options", None), virt_cls, "camoufox"
    except ImportError as exc:
        raise RuntimeError(
            "当前配置了 BROWSER_ENGINE=camoucat，但环境中未安装 camoucat（请运行 pip install camoucat && python -m camoucat fetch）。"
        ) from exc


def _resolve_camoucat_headless(run_headless: bool) -> Any:
    raw = os.getenv("CAMOUCAT_HEADLESS", "").strip().lower()
    if raw == "virtual":
        return "virtual"
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    if sys.platform.startswith("linux"):
        # 如果 app.py 已经拉起 1920x1080 的 Xvfb（DISPLAY 已就绪），直接走非无头模式出完整 WebGL；
        # 否则走 Camoucat 自带的 virtual 虚拟显示模式。
        return False if os.environ.get("DISPLAY") else "virtual"
    return run_headless


def _patch_virtual_display_resolution(virt_cls: Any, window: tuple[int, int]) -> None:
    if virt_cls is None or not hasattr(virt_cls, "xvfb_args"):
        return
    w, h = window
    target = f"{w}x{h}x24"
    try:
        args = getattr(virt_cls, "xvfb_args")
        if isinstance(args, (list, tuple)):
            patched = tuple(
                re.sub(r"\b\d+x\d+x\d+\b", target, str(a)) if "x" in str(a) and str(a).endswith("x24") else a
                for a in args
            )
            setattr(virt_cls, "xvfb_args", patched)
    except Exception:
        pass


def _ensure_linux_software_webgl_env() -> None:
    """无物理 GPU 的 Linux 容器中启用 Mesa llvmpipe 软件渲染，确保 WebGL 可用。"""
    if not sys.platform.startswith("linux"):
        return
    if not os.path.exists("/dev/dri"):
        os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
        os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")


@contextlib.asynccontextmanager
async def _profile_file_lock(lock_file: Path) -> AsyncIterator[None]:
    """同一账号的持久化 Firefox Profile 独占文件锁，防止并发任务冲突。"""
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return

    handle = lock_file.open("a+", encoding="utf-8")
    try:
        await asyncio.to_thread(fcntl.flock, handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        handle.close()


def _maybe_wait_for_debug_pause(debug_pause: bool) -> None:
    """仅在交互式终端中等待回车，避免后台子进程触发 EOFError 导致浏览器未关闭。"""
    if not debug_pause:
        return
    stdin = getattr(sys, "stdin", None)
    if stdin is None or not hasattr(stdin, "isatty") or not stdin.isatty():
        return
    with contextlib.suppress(EOFError, OSError):
        input("按回车键关闭浏览器...")


@contextlib.asynccontextmanager
async def open_browser_context(
    *,
    engine: str,
    state_file: str,
    snapshot_data: Any,
    proxy_server: Optional[str],
    run_headless: bool,
    chromium_launch_args_fn: Callable[[], list[str]],
    chromium_channel_fn: Callable[[], str],
    chromium_context_builder_fn: Callable[[str, Any], tuple[Any, dict[str, Any]]],
    debug_pause: bool = False,
) -> AsyncIterator[Any]:
    """
    统一浏览器上下文管理器：
    - `engine == "chromium"`: 使用原有 Playwright Chromium 流程。
    - `engine == "camoucat"`: 使用 Camoucat 持久化 Profile + 固定身份 + 虚拟显示 WebGL。
    """
    if engine != "camoucat":
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "headless": run_headless,
                "args": chromium_launch_args_fn(),
                "channel": chromium_channel_fn(),
            }
            parsed_proxy = parse_proxy_for_playwright(proxy_server)
            if parsed_proxy:
                launch_kwargs["proxy"] = parsed_proxy

            browser = await p.chromium.launch(**launch_kwargs)
            try:
                storage_state_arg, context_kwargs = chromium_context_builder_fn(
                    state_file, snapshot_data
                )
                context = await browser.new_context(
                    storage_state=storage_state_arg, **context_kwargs
                )
                yield context
            finally:
                try:
                    _maybe_wait_for_debug_pause(debug_pause)
                finally:
                    await browser.close()
        return

    # ==================== Camoucat 持久化固定身份引擎 ====================
    async_cls, launch_options_fn, virt_cls, pkg_name = _import_camoucat()
    paths = resolve_camoucat_profile_paths(state_file)
    paths["user_data_dir"].mkdir(parents=True, exist_ok=True)

    os_name = os.getenv("CAMOUCAT_OS", DEFAULT_CAMOUCAT_OS).strip() or DEFAULT_CAMOUCAT_OS
    locale = os.getenv("CAMOUCAT_LOCALE", DEFAULT_CAMOUCAT_LOCALE).strip() or DEFAULT_CAMOUCAT_LOCALE
    timezone = os.getenv("CAMOUCAT_TIMEZONE", DEFAULT_CAMOUCAT_TIMEZONE).strip() or DEFAULT_CAMOUCAT_TIMEZONE
    window = parse_window_size()
    headless_mode = _resolve_camoucat_headless(run_headless)

    _ensure_linux_software_webgl_env()
    if headless_mode == "virtual":
        _patch_virtual_display_resolution(virt_cls, window)

    async with _profile_file_lock(paths["lock_file"]):
        identity = _load_or_create_camoucat_identity(
            paths["identity_file"],
            os_name=os_name,
            locale=locale,
            timezone=timezone,
            window=window,
            launch_options_fn=launch_options_fn,
        )

        camou_kwargs: dict[str, Any] = {
            "persistent_context": True,
            "user_data_dir": str(paths["user_data_dir"].resolve()),
            "headless": headless_mode,
            "os": identity["os"],
            "locale": identity["locale"],
            "window": identity["window"],
            "config": identity["config"],
            "humanize": os.getenv("CAMOUCAT_HUMANIZE", "true").strip().lower() not in ("0", "false", "no", "off"),
            "i_know_what_im_doing": True,
        }
        parsed_proxy = parse_proxy_for_playwright(proxy_server)
        if parsed_proxy:
            camou_kwargs["proxy"] = parsed_proxy

        # 只传当前已安装 Camoucat 版本支持的参数
        sig = inspect.signature(async_cls.__init__)
        if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            camou_kwargs = {k: v for k, v in camou_kwargs.items() if k in sig.parameters}

        print(
            f"[{pkg_name}] 启动持久化浏览器: profile={paths['user_data_dir']} | "
            f"os={identity['os']} | locale={identity['locale']} | tz={identity['timezone']} | "
            f"window={identity['window'][0]}x{identity['window'][1]} | headless={headless_mode} | "
            f"proxy={parsed_proxy['server'] if parsed_proxy else '直连'}"
        )

        async with async_cls(**camou_kwargs) as context:
            await sync_cookies_if_needed(
                context,
                state_file=state_file,
                snapshot_data=snapshot_data,
                cookie_sync_file=paths["cookie_sync_file"],
            )
            try:
                yield context
            finally:
                _maybe_wait_for_debug_pause(debug_pause)
