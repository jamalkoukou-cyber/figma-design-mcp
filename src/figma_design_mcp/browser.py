"""Logged-in Figma in a persistent Chromium profile.

One browser, one page, reused across tool calls: opening a Figma file costs
several seconds, so the session stays alive until `figma_close` or exit.
Every known failure is a FigmaError with a stable code the agent can act on
(LOGIN_REQUIRED, PROFILE_IN_USE, NODE_NOT_FOUND, ...).
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

NODE_ID_RE = re.compile(r"node-id=([0-9]+)(?:-|%3A|:)([0-9]+)")
FILE_KEY_RE = re.compile(r"figma\.com/(?:file|design|board|proto)/([A-Za-z0-9]+)")
AUTH_COOKIE = "__Host-figma.authn"


class FigmaError(Exception):
    """A known failure with a stable code."""

    def __init__(self, code: str, **extra: Any) -> None:
        super().__init__(code)
        self.code = code
        self.extra = {k: v for k, v in extra.items() if v is not None}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, **self.extra}


def node_id_from_url(url: str) -> str:
    """'node-id=12-345' -> the Plugin API id '12:345'."""
    m = NODE_ID_RE.search(url)
    return f"{m.group(1)}:{m.group(2)}" if m else ""


def file_key_from_url(url: str) -> str:
    m = FILE_KEY_RE.search(url)
    return m.group(1) if m else ""


def profile_dir() -> Path:
    return Path(os.environ.get("FIGMA_PROFILE", Path.home() / ".figma-design-mcp" / "profile"))


def _profile_in_use(directory: Path) -> bool:
    """True while a live Chromium holds the profile's SingletonLock."""
    lock = directory / "SingletonLock"
    try:
        target = os.readlink(lock)
    except OSError:
        return False
    _, _, pid_text = target.rpartition("-")
    try:
        pid = int(pid_text)
    except ValueError:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


@dataclass
class Session:
    """An open Figma file. Not thread-safe: calls are serialised by `lock`."""

    playwright: Any = None
    context: BrowserContext | None = None
    page: Page | None = None
    url: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def open(self) -> bool:
        return self.page is not None and not self.page.is_closed()

    async def close(self) -> None:
        for shut in (getattr(self.context, "close", None), getattr(self.playwright, "stop", None)):
            if shut:
                try:
                    await shut()
                except Exception:
                    pass
        self.context = self.page = self.playwright = None
        self.url = ""

    async def _launch(self, headless: bool) -> None:
        directory = profile_dir()
        directory.mkdir(parents=True, exist_ok=True)
        if _profile_in_use(directory):
            raise FigmaError("PROFILE_IN_USE", hint="close the other Figma browser window (or the login window) first")
        self.playwright = await async_playwright().start()
        try:
            self.context = await self.playwright.chromium.launch_persistent_context(
                str(directory),
                headless=headless,
                viewport={"width": 1600, "height": 1000},
                accept_downloads=True,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced as a coded error
            await self.close()
            if "ProcessSingleton" in str(exc):
                raise FigmaError("PROFILE_IN_USE", detail=str(exc)) from exc
            raise FigmaError("LAUNCH_FAILED", detail=str(exc)) from exc
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()

    async def logged_in(self) -> bool:
        if not self.context:
            return False
        for cookie in await self.context.cookies("https://www.figma.com"):
            if cookie.get("name") == AUTH_COOKIE and cookie.get("value"):
                return True
        return False

    async def goto(self, url: str, headless: bool = False, wait_login_secs: int = 0) -> None:
        """Open `url`, launching the browser the first time. Same file -> no reload.

        Login is proven by the Plugin API appearing, not by the cookie jar: on
        macOS a headful Chromium whose Keychain prompt was refused reads back
        zero cookies while still being logged in, and a logged-out tab opens
        the file read-only with no `window.figma` at all.
        """
        if not self.open:
            await self._launch(headless)
        if wait_login_secs > 0 and not await self.logged_in():
            await self._wait_for_login(wait_login_secs)

        same_file = file_key_from_url(url) and file_key_from_url(url) == file_key_from_url(self.url)
        if same_file and self.page.url.startswith("https://www.figma.com"):
            self.url = url
            return

        response = await self.page.goto(url, wait_until="domcontentloaded")
        if "/login" in self.page.url:
            raise FigmaError("LOGIN_REQUIRED", hint="the Figma session expired: run figma_login")
        if response is not None and response.status == 403:
            raise FigmaError(
                "ACCESS_DENIED", url=url,
                hint="wrong link, no access, or headless mode (Figma's CDN answers 403 to headless Chromium: unset FIGMA_HEADLESS)",
            )
        try:
            await self.page.locator("canvas").first.wait_for(timeout=60_000)
        except Exception as exc:  # noqa: BLE001
            if "/login" in self.page.url:
                raise FigmaError("LOGIN_REQUIRED") from exc
            raise FigmaError("OPEN_FAILED", detail=str(exc)) from exc
        await self._wait_for_api()
        self.url = url

    async def _wait_for_api(self, seconds: int = 30) -> None:
        """The file is really open to us once window.figma exists."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            if await self.page.evaluate("() => typeof window.figma !== 'undefined'"):
                await self.page.wait_for_timeout(2000)  # let the file finish loading
                return
            await self.page.wait_for_timeout(1000)
        raise FigmaError(
            "LOGIN_REQUIRED",
            hint="the file opened without edit access: run figma_login (on macOS allow the Chromium keychain prompt), "
                 "or check that this account can edit the file",
        )

    async def login(self, seconds: int) -> bool:
        """Open a visible window and wait for a Figma login to complete."""
        if not self.open:
            await self._launch(headless=False)
        await self._wait_for_login(seconds)
        return await self.logged_in() or "/login" not in self.page.url

    async def _wait_for_login(self, seconds: int) -> None:
        await self.page.goto("https://www.figma.com/login", wait_until="domcontentloaded")
        deadline = time.time() + seconds
        while time.time() < deadline:
            # Either the cookie shows up, or Figma has moved us off /login.
            if await self.logged_in() or "/login" not in self.page.url:
                return
            await self.page.wait_for_timeout(1000)
        raise FigmaError("LOGIN_REQUIRED", hint="no Figma login was completed in the browser window")

    async def evaluate(self, js: str, arg: Any = None, timeout_s: int = 45) -> dict[str, Any]:
        """Run Plugin API JS, waiting for window.figma to appear.

        Returns the raw object, an {"error": ...} payload included.
        """
        deadline = time.time() + timeout_s
        while True:
            try:
                result = await self.page.evaluate(js, arg)
            except Exception as exc:  # noqa: BLE001
                detail = str(exc)
                code = "SCRIPT_SYNTAX_ERROR" if "SyntaxError" in detail else "EVALUATE_FAILED"
                raise FigmaError(code, detail=detail) from exc
            if not isinstance(result, dict):
                return {"result": result}
            if result.get("error") != "NO_API" or time.time() > deadline:
                return result
            await self.page.wait_for_timeout(1000)

    async def call(self, js: str, arg: Any = None, timeout_s: int = 45) -> dict[str, Any]:
        """evaluate(), but a returned error code is raised as a FigmaError."""
        result = await self.evaluate(js, arg, timeout_s)
        code = result.get("error")
        if isinstance(code, str):
            extra = {k: v for k, v in result.items() if k not in ("error",)}
            raise FigmaError(code, **extra)
        return result


SESSION = Session()


async def session_for(url: str, headless: bool = False, wait_login_secs: int = 0) -> Session:
    await SESSION.goto(url, headless=headless, wait_login_secs=wait_login_secs)
    return SESSION
