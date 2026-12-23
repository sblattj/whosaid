"""One send from a Teams tab that is hidden (another tab is in front of it, or its window is minimized).

Only a tab an agent opened is used: cdp-toolkit leaves an origin record for each one it opens. Any other hidden tab is
the user's own and is left alone. Two steps, in this order:

quiet  focus emulation on the sender's own connection. The page acts as if it were in front and nothing moves on the
       screen. The browser ends it when it is turned off or when the connection closes. In Vivaldi the mouse press
       takes the keyboard from the tab in front, so the command that gives it back is queued in the same burst as the
       press (measured: about 0.3 ms without focus). When that can't be set up, this step fails before any press.
front  only when the quiet step failed: the tab is brought forward over a second connection (the sender's own may never
       activate a tab), for at most FRONT_SECS, and only once the keyboard and mouse have been still for IDLE_SECS. Input
       while it is in front ends the send before the press. A timer of its own gives the front back, so a slow page or
       check can't hold it. What was in front is read first; when it can't be read, the front is not taken.

Nothing here presses, types or sends. A dry run never takes the front.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import drafts_stager as ds

FRONT_SECS = 5.0  # the tab is in front for at most this long, giving back included
BACK_SECS = 1.5  # of that, kept for giving the front back
PRESS_SECS = 0.5  # with less than this left before the give-back, the press is not made
AIM_SECS = 0.5  # the press comes at most this long after the last look at the page
IDLE_SECS = 2.0  # no keyboard or mouse input for this long before the tab is brought forward
IDLE_WAIT = 30.0  # how long to wait for that
TYPING = "not sent, you were typing: the keyboard or mouse was in use"
LOOK_SECS = 8.0  # finding out what is in front, before the tab is brought forward
LOCK_ENV = "WHOSAID_FRONT_LOCK"
LOCK_TTL = 120.0
VIVALDI = "chrome-extension://mpognobbkildjkofajifpdfhcoklimli/"

JS_FOCUS = "return document.hasFocus()"
JS_LAYOUT = r"""
const R=e=>{const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height].map(Math.round)};
return JSON.stringify([innerWidth,innerHeight,
  [...document.querySelectorAll('[data-tid^="ckeditor"],[contenteditable="true"],button[data-tid*="send" i]')].map(R)]);
"""
# The cursor leaves the box before the tab comes forward: a key typed in that moment lands nowhere.
JS_BLUR = "const e=document.activeElement;if(e&&e!==document.body)e.blur();return true"
# What had the keyboard in this window: the focused element (a webview is a tab's page), else the page on show.
_JS_HOLDER = ("const W=[...document.querySelectorAll('webview')],R=w=>w.getBoundingClientRect();"
              "const a=document.activeElement,h=a&&a!==document.body?a:W.find(w=>R(w).width>0&&R(w).height>0&&"
              "getComputedStyle(w).visibility==='visible');")
JS_UI = _JS_HOLDER + "return {has:W.some(w=>w.src===A.url),n:W.length,ready:!!h}"
JS_UI_REFOCUS = _JS_HOLDER + "if(!h)return false;h.blur();h.focus();return true"


class StepFailed(Exception):
    def __init__(self, step: str, why: str):
        super().__init__(why)
        self.step, self.why = step, why


def agent_opened(target: str) -> bool:
    """True when cdp-toolkit recorded that an agent opened this browser tab. Never a guess: no record is a no."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", target or ""):
        return False
    path = Path(os.environ.get("CDP_ARTIFACT_DIR") or "/tmp/cdp-toolkit") / f"origin-chrome-{target}.json"
    try:
        if path.stat().st_uid != os.getuid():
            return False
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(rec, dict) and rec.get("backend") == "chrome" and rec.get("targetId") == target
            and rec.get("openedBy") in ("cli", "server"))


def idle_secs() -> float | None:
    """Seconds since the last keyboard or mouse input on this Mac; None where it can't be read."""
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-r", "-d", "1", "-k", "HIDIdleTime"],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.findall(r'"HIDIdleTime" = (\d+)', out)
    return min(map(int, found)) / 1e9 if found else None


class FrontLock:
    """One foreground job at a time. A directory holding an owner file, renamed into place: the fleet kit's lock
    protocol, so WHOSAID_FRONT_LOCK can name its lock. One older than LOCK_TTL was left by a killed process."""

    def __init__(self, path: Path):
        self.path = path
        self.owner = f"whosaid drafts send pid {os.getpid()} on {socket.gethostname()}\n{time.time():f}\n"

    def _place(self) -> bool:
        tmp = self.path.with_name(f"{self.path.name}.new.{os.getpid()}.{time.time_ns()}")
        tmp.mkdir()
        (tmp / "owner").write_text(self.owner, encoding="utf-8")
        try:
            os.rename(tmp, self.path)
            return True
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
            return False

    def _age(self) -> float:
        try:
            at = float((self.path / "owner").read_text(encoding="utf-8").split("\n")[1])
        except (OSError, ValueError, IndexError):
            try:
                at = self.path.stat().st_mtime
            except OSError:
                return 0.0
        return time.time() - at

    def _read(self, path: Path) -> str | None:
        try:
            return (path / "owner").read_text(encoding="utf-8")
        except OSError:
            return None

    def take(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # whosaid's own jobs one at a time: with three on one stale lock, moving a live one back could come too late
        with self.path.with_name(self.path.name + ".takeover").open("ab") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            return self._take()

    def _take(self) -> bool:
        if not self.path.exists() and self._place():
            return True
        stale = self._read(self.path)
        if self._age() <= LOCK_TTL:
            return False
        aside = self.path.with_name(f"{self.path.name}.stale.{os.getpid()}.{time.time_ns()}")
        try:
            os.rename(self.path, aside)
        except OSError:
            return False
        if self._read(aside) != stale:  # another job replaced the stale lock meanwhile: this one is live
            try:
                os.rename(aside, self.path)
            except OSError:
                pass
            return False
        shutil.rmtree(aside, ignore_errors=True)
        return self._place()

    def release(self) -> None:
        if self._read(self.path) == self.owner:
            shutil.rmtree(self.path, ignore_errors=True)


async def finished(work) -> bool:
    """Wait until work is done, even when the send is told to stop meanwhile. True when it was: the caller decides."""
    task, stopped = asyncio.ensure_future(work), False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            stopped = True
        except Exception:  # noqa: BLE001 - raised below
            break
    task.result()
    return stopped


class HiddenTab:
    """The tab step of one send. step is what the receipt reports: way is how the page was when Send was pressed
    (visible, quiet, front, or none: never visible); failed is the step that ended it, or put-back when the user's
    tab, app or keyboard focus did not come back."""

    def __init__(self, c: ds.CDP, target: str, ws_url: str, step: dict, lock: Path):
        self.c, self.target, self.ws_url, self.step = c, target, ws_url, step
        self.session = c.session  # emulation is tied to this session; the page is attached again later
        self.lock = FrontLock(Path(os.environ.get(LOCK_ENV) or lock))
        self.emulating = self.pressed = self.had_focus = False
        self.off = False  # the browser confirmed that emulation is off
        self.ui: list[str] = []  # Vivaldi's window pages, attached
        self.other: ds.CDP | None = None
        self.wsock = None
        self.took = self.locked = False
        self.holder: str | None = None  # the tab that had the keyboard, in any window
        self.app: int | None = None
        self.browser: set[int] = set()  # the browser's own pid
        self.his: list[str] = []  # tabs to put back, the one in the agent tab's window first
        self.ends = self.since = 0.0
        self.aimed_at: float | None = None  # when the send last saw its button in the right chat
        self.timer: asyncio.Task | None = None
        self.back: asyncio.Task | None = None

    # ---- shared

    @staticmethod
    async def _in(c: ds.CDP, sid: str, name: str, js: str, secs: float = 2.0, **args):
        async with asyncio.timeout(secs):
            r = await c.send("Runtime.evaluate", {"expression": ds.op(name, js, **args), "awaitPromise": True,
                                                  "returnByValue": True, "userGesture": name == "ui_refocus"}, sid)
        if r.get("exceptionDetails"):
            raise ds.StagerError("script error reading the page")
        return (r.get("result") or {}).get("value")

    def _failed(self, step: str) -> None:
        if self.step["failed"] != "put-back":  # the one the user has to see to
            self.step["failed"] = step

    async def _idle(self) -> float | None:
        idle = await asyncio.to_thread(idle_secs)
        if idle is None:
            self.step["idle"] = "unread"  # the receipt says the typing check was skipped
        return idle

    async def visible(self) -> bool:
        return await self._in(self.c, self.session, "visibility", ds.JS_VISIBILITY) == "visible"

    async def settle(self, still: float, cap: float) -> None:
        """Teams lays the page out again once it counts as visible, so the Send button moves. Wait until the layout
        has held for `still` seconds, at most cap. The send's own hit test decides after this, whatever happened."""
        end, last, since = time.monotonic() + cap, None, time.monotonic()
        while time.monotonic() < end:
            now = await self._in(self.c, self.session, "layout", JS_LAYOUT)
            if now != last:
                last, since = now, time.monotonic()
            elif time.monotonic() - since >= still:
                return
            await ds.nap(0.1)

    # ---- quiet

    async def _keyboard(self) -> None:
        """Attach Vivaldi's page for the window the agent's tab is in: the keyboard is given back through it."""
        tabs = (await self.c.send("Target.getTargets")).get("targetInfos", [])
        if not any(str(t.get("url", "")).startswith(VIVALDI) for t in tabs):
            return  # not Vivaldi: the press leaves the keyboard where it is
        url = next((t.get("url") for t in tabs if t.get("targetId") == self.target), "")
        rows = []
        for t in tabs:
            if str(t.get("url", "")).startswith(VIVALDI + "window.html"):
                sid = (await self.c.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True}))["sessionId"]
                got = await self._in(self.c, sid, "ui_window", JS_UI, url=url) or {}
                if got.get("n") and got.get("ready"):
                    rows.append((sid, got.get("has")))
        self.ui = [sid for sid, has in rows if has] or [sid for sid, _ in rows]
        if not self.ui:
            raise StepFailed("quiet", "the browser gave no way to put the keyboard back in the front tab")

    async def quiet(self) -> None:
        try:
            async with asyncio.timeout(12):
                self.had_focus = await self._in(self.c, self.session, "has_focus", JS_FOCUS) is True
                await self._keyboard()
                self.emulating = True  # before the call: one that failed half way is turned off too
                await self.c.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, self.session)
                if not await self.visible():
                    raise StepFailed("quiet", "the page still read hidden with focus emulation on")
                await self.settle(1.0, 4.0)
                if not await self.visible():
                    raise StepFailed("quiet", "the page read hidden again with focus emulation on")
        except StepFailed:
            raise
        except Exception as exc:  # noqa: BLE001 - a closed connection too
            raise StepFailed("quiet", str(exc) or "the browser did not answer in time") from exc
        self.step["way"] = "quiet"

    async def unquiet(self) -> None:
        if not self.emulating:
            return
        try:
            async with asyncio.timeout(2):
                await self.c.send("Emulation.setFocusEmulationEnabled", {"enabled": False}, self.session)
            self.off = True
        except Exception:  # noqa: BLE001
            pass  # it ends with the connection, which closes right after
        self.emulating = False

    def after_press(self) -> list[tuple[str, dict, str]]:
        """Commands to queue in the same burst as the press, on the sender's connection. After the front way the page is
        about to be hidden again: emulation keeps it running while the send is confirmed, where it works."""
        if self.step["way"] == "front":
            self.emulating = True
            return [("Emulation.setFocusEmulationEnabled", {"enabled": True}, self.session)]
        return [("Runtime.evaluate", {"expression": ds.op("ui_refocus", JS_UI_REFOCUS), "returnByValue": True,
                                      "userGesture": True}, sid) for sid in self.ui]

    async def _check_keyboard(self) -> None:
        """After emulation is off, the Teams tab must not still hold the keyboard."""
        if not (self.pressed and self.ui and self.step["way"] == "quiet") or self.had_focus:
            return
        try:
            # the page still reads visible for some ms after emulation is off (up to 15 measured in Vivaldi)
            end = time.monotonic() + 1
            while self.off and await self.visible():
                if time.monotonic() >= end:
                    return  # the user opened it
                await ds.nap(0.02)
            for last in (False, True):
                if await self._in(self.c, self.session, "has_focus", JS_FOCUS) is not True:
                    return
                if not last:
                    for sid in self.ui:
                        await self._in(self.c, sid, "ui_refocus", JS_UI_REFOCUS)
                    await ds.nap(0.1)
        except Exception:  # noqa: BLE001 - not known to be back
            pass
        self.step["failed"] = "put-back"

    # ---- front

    async def _what_is_in_front(self) -> None:
        """What to put back: the one visible tab in the agent tab's window and, when the browser is the front app, the
        one tab that has the keyboard. Known for certain, or nothing is moved. A hidden tab another agent keeps awake
        with focus emulation reads visible and focused too. Emulation lasts only while its client is attached, and the
        browser says which tabs have one: such a tab is never taken at its word. A tab that doesn't answer (a
        hibernated one never does) is no answer."""
        o = self.other
        listed = [t for t in (await o.send("Target.getTargets")).get("targetInfos", []) if t.get("type") == "page"]
        tabs = [t["targetId"] for t in listed]
        gate = asyncio.Semaphore(64)

        async def ask(tid: str):
            async with gate:
                sid = win = None
                try:
                    async with asyncio.timeout(1.5):
                        win = (await o.send("Browser.getWindowForTarget", {"targetId": tid}))["windowId"]
                        if tid == self.target:
                            return tid, win, False, False
                        sid = (await o.send("Target.attachToTarget", {"targetId": tid, "flatten": True}))["sessionId"]
                        seen = await self._in(o, sid, "front_state",
                                              "return [document.visibilityState,document.hasFocus()]")
                        return tid, win, seen[0] == "visible", seen[1] is True
                except (ds.StagerError, TimeoutError, KeyError, TypeError, IndexError) as exc:
                    if win is None and isinstance(exc, ds.StagerError):
                        return None  # in no window
                    return tid, win, False, False
                finally:
                    if sid:
                        try:
                            async with asyncio.timeout(1):
                                await o.send("Target.detachFromTarget", {"sessionId": sid})
                        except (ds.StagerError, TimeoutError):
                            pass

        rows = [r for r in await asyncio.gather(*(ask(t) for t in tabs)) if r]
        mine = next((win for tid, win, _, _ in rows if tid == self.target), None)
        # looked at before and after our own sessions, which are closed again by now
        listed += (await o.send("Target.getTargets")).get("targetInfos", [])
        held = {t["targetId"] for t in listed if t.get("attached") is not False}

        def shown(win) -> list[str]:
            return [r[0] for r in rows if r[1] == win and r[2]]

        async def minimized(tid: str) -> bool:
            bounds = (await o.send("Browser.getWindowForTarget", {"targetId": tid})).get("bounds") or {}
            return bounds.get("windowState") == "minimized"

        here = shown(mine)
        if mine is None or len(here) != 1 or here[0] in held:
            raise StepFailed("front", "could not tell which tab was in front, so it could not be put back")
        if await minimized(self.target):
            raise StepFailed("front", "its window is minimized, and it could not be put back that way")
        self.his, self.holder = here, None
        self.app = await asyncio.to_thread(ds.front_app_pid)
        if self.app is None and sys.platform == "darwin" and os.environ.get("WHOSAID_STAGER_RESTORE_FRONT", "1") != "0":
            raise StepFailed("front", "could not tell which app was in front, so it could not be put back")
        if self.app is not None:
            procs = (await o.send("SystemInfo.getProcessInfo")).get("processInfo") or []
            self.browser = {p.get("id") for p in procs if p.get("type") == "browser"}
            if not self.browser:
                raise StepFailed("front", "could not tell whether the browser was in front, so it could not be put back")
            if self.app not in self.browser:
                return  # the keyboard is in another app, whatever a page says
        focused = [r for r in rows if r[3]]
        if (len(focused) != 1 or focused[0][0] in held or len(shown(focused[0][1])) != 1
                or await minimized(focused[0][0])):
            raise StepFailed("front", "could not tell where the keyboard was, so it could not be put back")
        self.holder = focused[0][0]
        if self.holder not in here:
            self.his = [*here, self.holder]

    async def front(self) -> None:
        self.step["failed"] = "front"  # until it worked
        try:
            try:
                from websockets.asyncio.client import connect
            except ImportError:  # older websockets
                from websockets import connect
            async with asyncio.timeout(LOOK_SECS + FRONT_SECS):
                self.wsock = await connect(self.ws_url, max_size=None, ping_interval=None)
                self.other = ds.CDP(self.wsock)
                self.other.reader.add_done_callback(lambda t: t.cancelled() or t.exception())
            end = time.monotonic() + IDLE_WAIT
            while True:
                await self._until_idle(end)  # without the lock: another job may go first
                async with asyncio.timeout(LOOK_SECS + FRONT_SECS):
                    await self._take_lock()
                    async with asyncio.timeout(LOOK_SECS):
                        await self._what_is_in_front()
                    await self._in(self.c, self.session, "blur", JS_BLUR)
                idle = await self._idle()
                if idle is None or idle >= IDLE_SECS:
                    break
                self.lock.release()  # input again meanwhile: wait again, within the same limit
                self.locked = False
            self.since = time.monotonic()
            self.took = True  # before the call: one that failed half way is put back too
            self.ends = time.monotonic() + FRONT_SECS - BACK_SECS
            self.timer = asyncio.create_task(self._timer())
            async with asyncio.timeout(FRONT_SECS - BACK_SECS):
                await self.other.send("Target.activateTarget", {"targetId": self.target})
                while not await self.visible():
                    await ds.nap(0.1)
                await self.settle(0.6, 1.5)
        except StepFailed:
            raise
        except Exception as exc:  # noqa: BLE001 - a closed connection too
            why = "the page still read hidden in front" if self.took and isinstance(exc, TimeoutError) else \
                str(exc) or "the browser did not answer in time"
            raise StepFailed("front", why) from exc
        self.step["way"] = "front"
        if self.step["failed"] == "front":
            self.step["failed"] = None

    async def _take_lock(self) -> None:
        end = time.monotonic() + FRONT_SECS
        while not self.lock.take():
            if time.monotonic() >= end:
                raise StepFailed("front", "another job is using the front of the browser")
            await ds.nap(0.1)
        self.locked = True

    async def _until_idle(self, end: float) -> None:
        while True:
            idle = await self._idle()
            if idle is None or idle >= IDLE_SECS:
                return
            if time.monotonic() >= end:
                raise StepFailed("front", TYPING)
            await ds.nap(min(IDLE_SECS - idle + 0.05, 0.5))

    async def _timer(self) -> None:
        await asyncio.sleep(max(0.0, self.ends - time.monotonic()))
        await self.give_back()

    async def give_back(self) -> None:
        """Put the user's tab and app back, once, whoever asks first. A cancelled asker doesn't stop it."""
        if self.back is None:
            self.back = asyncio.create_task(self._give_back())
        await asyncio.shield(self.back)

    def _stays(self, now: int | None, app: int) -> int:
        """The app to leave in front: one the user went to meanwhile, else the one from before."""
        return app if now is None or now in self.browser else now

    async def _give_back(self) -> None:
        ok = not self.took  # until everything below was seen to be back
        try:
            if self.took:
                app = self.app
                if app is not None:
                    with contextlib.suppress(TimeoutError):  # the tab goes back in time, whatever this read does
                        async with asyncio.timeout(0.3):
                            app = self._stays(await asyncio.to_thread(ds.front_app_pid), app)
                try:
                    for tid in self.his:
                        async with asyncio.timeout(1):
                            await self.other.send("Target.activateTarget", {"targetId": tid})
                    ok = await self._reads_visible(self.his[0])
                except (Exception, asyncio.CancelledError):  # noqa: BLE001 - reported as put-back, never as a failed
                    ok = False  # send; the app still comes back
                if app is not None:
                    # the browser may take the front a moment after its tab was switched: look again
                    end = time.monotonic() + (0 if app in self.browser else 0.3)
                    while True:
                        now = await asyncio.to_thread(ds.front_app_pid)
                        app = self._stays(now, app)
                        back = now == app
                        if not back:
                            back = (await asyncio.to_thread(ds.restore_front_app, app)
                                    or await asyncio.to_thread(ds.front_app_pid) == app)
                        if time.monotonic() >= end:
                            break
                        await ds.nap(0.1)
                    ok = back and ok
                if ok and self.holder and app == self.app:
                    ok = await self._has_keyboard(self.holder)
                if time.monotonic() - self.since > FRONT_SECS:  # back, but later than promised
                    ok = False
        except Exception:  # noqa: BLE001
            ok = False
        finally:
            if self.locked:
                self.lock.release()
            if not ok:
                self.step["failed"] = "put-back"

    async def _reads_visible(self, tid: str) -> bool:
        async with asyncio.timeout(1):
            sid = (await self.other.send("Target.attachToTarget", {"targetId": tid, "flatten": True}))["sessionId"]
            while await self._in(self.other, sid, "visibility", ds.JS_VISIBILITY, 1.0) != "visible":
                await ds.nap(0.05)
        return True

    async def _has_keyboard(self, tid: str) -> bool:
        """The user's tab had the keyboard before: it has it again."""
        async with asyncio.timeout(1):
            sid = (await self.other.send("Target.attachToTarget", {"targetId": tid, "flatten": True}))["sessionId"]
            while await self._in(self.other, sid, "has_focus", JS_FOCUS, 1.0) is not True:
                await ds.nap(0.05)
        return True

    # ---- the send's side

    async def open(self, dry_run: bool) -> None:
        """Make the page visible, or raise StepFailed with nothing pressed. A dry run stops at the quiet step."""
        if not agent_opened(self.target):
            self.step["failed"] = "quiet"
            raise StepFailed("quiet", "no agent opened this tab, so it was left alone")
        try:
            await self.quiet()
        except StepFailed as exc:
            self.step["failed"] = exc.step
            await self.unquiet()  # so that "visible" means really in front from here on
            if dry_run:
                return  # nothing is pressed, and the send repeats every check
            try:
                await self.front()
            except StepFailed as last:
                self._failed(last.step)
                raise

    async def ready(self) -> None:
        """Before the send's last checks: nobody typed, still visible, and the front not due back yet."""
        way = self.step["way"]
        if way == "front":
            idle = await self._idle()
            if idle is not None and idle < time.monotonic() - self.since:
                self._fail(way, TYPING)
            self.in_time(PRESS_SECS)
        try:
            seen = await self.visible()
        except Exception:  # noqa: BLE001
            seen = False
        if not seen:
            self._fail(way, "the page read hidden again before the press")

    def _fail(self, step: str, why: str):
        self._failed(step)
        raise StepFailed(step, why)

    def in_time(self, left: float = 0.2) -> None:
        """Nothing is pressed once the front is due back (the press would land in a hidden tab), or long after the last
        look at the page (it may show another chat by now)."""
        if self.step["way"] == "front" and (self.back or time.monotonic() > self.ends - left):
            self._fail("front", f"the checks took longer than the {FRONT_SECS:g} seconds in front")
        if self.aimed_at is not None and time.monotonic() - self.aimed_at > AIM_SECS:
            self._fail(self.step["way"], "writing the send log took too long, so the last look at the page was old")

    async def after(self) -> None:
        """Right after the press: the user's tab and app come back now, not once the send is confirmed. Never raises."""
        self.pressed = True
        if self.locked:
            try:
                await self.give_back()
            except Exception:  # noqa: BLE001
                self.step["failed"] = "put-back"

    async def close(self) -> None:
        """Everything off and back. Never raises, and a stop signal doesn't cut it short: the send is over by now, and
        nothing here may change its result."""
        await finished(self._close())

    async def _close(self) -> None:
        try:
            if self.locked:
                await self.give_back()
        except Exception:  # noqa: BLE001
            self.step["failed"] = "put-back"
        try:
            await self.unquiet()
            await self._check_keyboard()
        except Exception:  # noqa: BLE001
            self.step["failed"] = "put-back"
        if self.timer:
            self.timer.cancel()
        if self.other:
            self.other.reader.cancel()
        if self.wsock:
            try:
                async with asyncio.timeout(2):
                    await self.wsock.close()
            except Exception:  # noqa: BLE001
                pass
