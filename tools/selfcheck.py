"""自检 / 看门狗：随 LyricEcho 程序启动，在后台每 5 秒检查一次运行状态。

它会自动发现并记录这些问题：
  1. 程序自己退出了（记下最后几行日志 + 崩溃栈；带 --restart 时自动拉起）
  2. 起了多个实例 / 多个测试播放器同时在放同一首歌
  3. 悬浮窗跑到别的屏幕去了（双屏扩展时最烦的那个）
  4. 竖排列数超过设定行数（“两行唱着唱着变多行”）
  5. 歌词卡住：日志还在跳但画面几十秒一个字都没变
  6. 长时间没有识别结果（可能没声音 / 回环卡死 / 模型没加载）
  7. 歌词语种不符（中文歌配到韩文/英文歌词）
  8. 内存异常膨胀
  9. 日志里的 ERROR / 异常栈

产出（都在程序目录的 selfcheck\\ 下）：
  自检报告.md     —— 人看的汇总
  issues.jsonl    —— 机器看的流水
  heartbeat.txt   —— 心跳，用来确认自检自己还活着

用法：
  python tools\\selfcheck.py                 # 只检测、只记录（默认）
  python tools\\selfcheck.py --restart       # 程序挂了自动拉起（10 分钟内最多一次）
  python tools\\selfcheck.py --interval 5    # 检查周期（秒）
  python tools\\selfcheck.py --stop-once     # 只跑一轮就退出（做体检用）
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = APP_DIR / "selfcheck"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "LyricEcho"
LOG_PATH = DATA_DIR / "lyricecho.log"
ERR_PATH = DATA_DIR / "launch_err.log"
CFG_PATH = DATA_DIR / "config.json"

OUT_DIR.mkdir(parents=True, exist_ok=True)
REPORT = OUT_DIR / "自检报告.md"
ISSUES = OUT_DIR / "issues.jsonl"
HEARTBEAT = OUT_DIR / "heartbeat.txt"
LOCK = OUT_DIR / "selfcheck.lock"
QUIT_MARK = OUT_DIR / ".app_quit"

# ------------------------------------------------------------------ Win32
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def monitors():
    out = []

    def cb(hmon, hdc, lprc, data):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            w = mi.rcWork
            out.append({
                "rect": (r.left, r.top, r.right, r.bottom),
                "work": (w.left, w.top, w.right, w.bottom),
                "primary": bool(mi.dwFlags & 1),
            })
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    out.sort(key=lambda m: m["rect"][0])
    return out


def screen_index(x, y, mons):
    for i, m in enumerate(mons):
        l, t, r, b = m["rect"]
        if l <= x < r and t <= y < b:
            return i
    return -1


def windows_of(pids):
    res = []
    pids = set(pids)

    def cb(hwnd, data):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            r = RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                w, h = r.right - r.left, r.bottom - r.top
                if w > 80 and h > 60:
                    res.append({"hwnd": int(hwnd), "pid": pid.value,
                                "rect": (r.left, r.top, w, h)})
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    res.sort(key=lambda d: d["rect"][2] * d["rect"][3], reverse=True)
    return res


PS_CMD = (
    "$ErrorActionPreference='SilentlyContinue';"
    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" |"
    "Select-Object ProcessId,WorkingSetSize,CommandLine | ConvertTo-Json -Compress"
)


def procs():
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_CMD],
                           capture_output=True, timeout=25,
                           creationflags=0x08000000)
        raw_bytes = p.stdout or b""
        raw = ""
        for enc in ("utf-8-sig", "mbcs"):
            try:
                raw = raw_bytes.decode(enc)
                break
            except Exception:
                raw = raw_bytes.decode(enc, "replace") if enc == "mbcs" else ""
        raw = (raw or "").strip()
        if not raw:
            return []
        data = json.loads(raw)
        return data if isinstance(data, list) else [data]
    except Exception:
        return []


# ------------------------------------------------------------------ 日志
class LogTail:
    def __init__(self, path: Path):
        self.path = path
        self.pos = 0
        self.buf = ""
        try:
            # 从文件末尾开始：程序刚启动时不需要重放旧日志，
            # 否则每次重启都会把上一轮的历史当新问题重新记一遍。
            self.pos = path.stat().st_size
        except Exception:
            self.pos = 0

    def read_new(self):
        try:
            size = self.path.stat().st_size
        except Exception:
            return []
        if size < self.pos:          # 被截断/重建
            self.pos = 0
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read()
                self.pos = f.tell()
        except Exception:
            return []
        text = self.buf + chunk.decode("utf-8", "replace")
        lines = text.splitlines()
        self.buf = "" if text.endswith(("\n", "\r")) else (lines.pop() if lines else "")
        return lines


def tail(path: Path, n=40):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 20000))
            text = f.read().decode("utf-8", "replace")
        return text.splitlines()[-n:]
    except Exception:
        return []


# ------------------------------------------------------------------ 自检主体
class SelfCheck:
    def __init__(self, interval=5, restart=False, app_pid=0):
        self.interval = max(2, int(interval))
        self.restart = restart
        self.app_pid = int(app_pid or 0)
        self.exit_flag = False
        self.started = time.time()
        self.mons = monitors()
        self.tail = LogTail(LOG_PATH)
        self.last_issue: dict[str, float] = {}
        self.procs_cache = []
        self.procs_at = 0.0
        self.app_was_alive = None
        self.last_event_at = 0.0       # 最近一次“识别到/歌词就绪/自动测速”
        self.last_lyrics_at = 0.0      # 最近一次真的拿到歌词（判断画面卡住时要看它）
        self.last_rec_at = 0.0         # 最近一次“识别到”

        self.last_event_desc = ""
        self.last_song = ""
        self.last_shot_hash = ""
        self.shot_at = 0.0
        self.screen_baseline = None
        self.layout_warned_at = 0.0
        self.restart_at = 0.0
        self.stall_warned_at = 0.0
        self.events = 0
        self.startup_log_pos = None

    # -------------------------------------------------- 记录
    def issue(self, kind: str, detail: str, level="WARN", cooldown=600):
        key = f"{kind}|{detail[:60]}"
        now = time.time()
        if now - self.last_issue.get(key, 0) < cooldown:
            return
        self.last_issue[key] = now
        rec = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "level": level, "kind": kind, "detail": detail,
        }
        try:
            with open(ISSUES, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return rec

    def refresh_procs(self):
        self.procs_cache = procs()
        self.procs_at = time.time()

    def app_procs(self):
        return [p for p in self.procs_cache if "app.py" in (p.get("CommandLine") or "")]
    def test_procs(self):
        return [p for p in self.procs_cache if "play_wav" in (p.get("CommandLine") or "")]

    # -------------------------------------------------- 检查项
    def check_processes(self):
        # 旧实例的 app 已经没了、而锁被新实例拿走：说明程序重启过，旧自检直接收工，
        # 否则两份自检会互相覆盖报告，还会把“程序没在运行”一直喊下去。
        if self.app_pid and not _pid_alive(self.app_pid):
            other = 0
            try:
                other = int((LOCK.read_text("utf-8").split() or ["0"])[0])
            except Exception:
                other = 0
            if other and other != os.getpid() and _pid_alive(other):
                self.issue("SELFCHECK_TAKEOVER", "程序已重开，新自检接管，旧的退出", "INFO", 5)
                self.exit_flag = True
                return []
        alive = self.app_procs()
        if not alive:
            if self.app_was_alive is not False:
                clean = False
                try:
                    clean = QUIT_MARK.exists() and QUIT_MARK.stat().st_mtime >= self.started - 2
                except OSError:
                    clean = False
                if clean:
                    self.issue("APP_EXIT", "程序正常退出，自检收工（本次记录已保留）", "INFO", 10)
                    self.exit_flag = True
                else:
                    err = tail(ERR_PATH, 25)
                    self.issue("APP_DOWN", "程序没在运行。最后的 stderr：\n" + "\n".join(err[-12:]), "CRITICAL", 60)
                    if self.restart and time.time() - self.restart_at > 600:
                        self.restart_at = time.time()
                        try:
                            _launch_app()                     # 无黑框拉起 app.py
                            self.issue("APP_RESTART", "已自动重新拉起程序", "INFO", 60)
                        except Exception as e:
                            self.issue("APP_RESTART_FAIL", f"自动拉起失败：{e}", "ERROR", 60)
        elif self.app_was_alive is False:
            self.issue("APP_START", f"程序已启动（PID {alive[0]['ProcessId']}），开始记录", "INFO", 5)
        if len(alive) > 1:
            # venv 的 pythonw.exe 是启动器 stub，会和真进程成对出现，不算双开
            big = [p for p in alive if (p.get("WorkingSetSize") or 0) > 50 * 1048576]
            if len(big) > 1:
                self.issue("APP_MULTI", f"同时有 {len(big)} 个歌词程序在跑，会出现重复识别/抢音频", "WARN")
        if alive:
            mem = int((alive[0].get("WorkingSetSize") or 0) / 1048576)
            if mem > 1600:
                self.issue("MEM_HIGH", f"内存 {mem} MB，偏高", "WARN")
        tests = self.test_procs()
        if len(tests) > 1:
            self.issue("TEST_AUDIO_MULTI", f"有 {len(tests)} 个测试播放器同时在放音，会互相干扰识别", "WARN")
        self.app_was_alive = bool(alive)
        return alive

    def check_window(self, alive):
        if not alive:
            return None
        wins = windows_of([p["ProcessId"] for p in alive])
        if not wins:
            if time.time() - self.started > 25:      # 启动初期窗口还没建好，别误报
                self.issue("WINDOW_MISSING", "程序在跑，但看不到悬浮窗（可能被隐藏或卡在启动）", "WARN")
            return None
        # 进程下会有好几个窗口（托盘提示、控制台、悬浮窗），取面积最大的那个才是歌词窗
        wins.sort(key=lambda w: (w["rect"][2] - w["rect"][0]) * (w["rect"][3] - w["rect"][1]), reverse=True)
        w = wins[0]
        x, y, ww, hh = w["rect"]
        idx = screen_index(x + ww // 2, y + hh // 2, self.mons)
        mons = monitors()               # 分辨率/插拔可能变，实时取
        if self.screen_baseline is None:
            self.screen_baseline = idx
        elif idx != self.screen_baseline:
            recent = time.time() - self.last_event_at < 6
            self.issue("SCREEN_JUMP" if recent else "SCREEN_MOVED",
                       f"悬浮窗从屏 {self.screen_baseline} 跑到屏 {idx}"
                       + ("（正好在换歌/出歌词之后，像是被拉回去的）" if recent else "（可能是手动拖动）"),
                       "WARN" if recent else "INFO")
            self.screen_baseline = idx
        # 列数估算：竖排一行一列，列宽 ≈ 1.48×字号
        try:
            cfg = json.loads(CFG_PATH.read_text("utf-8"))
        except Exception:
            cfg = {}
        if cfg.get("vertical"):
            font = int(cfg.get("font_size") or 60)
            lines = int(cfg.get("lines") or 2)
            col_w = max(1, int(font * 1.48))
            cols = max(1, round((ww - 20) / col_w))
            if cols > lines + 1 and time.time() - self.layout_warned_at > 300:
                self.layout_warned_at = time.time()
                self.issue("LAYOUT_COLS",
                           f"竖排设了 {lines} 行，但窗口宽 {ww}px 相当于 {cols} 列（长句折列了）", "WARN")
        return w

    def check_log(self):
        for line in self.tail.read_new():
            if "识别到：" in line:
                self.events += 1
                self.last_event_at = time.time()
                self.last_rec_at = time.time()
                m = re.search(r"识别到：(.+?)（", line)
                if m:
                    self.last_song = m.group(1)
                self.last_event_desc = line.strip()[:160]
            elif "歌词就绪" in line or "自动测速" in line:
                self.last_event_at = time.time()
                self.last_event_desc = line.strip()[:160]
                if "歌词就绪" in line or "歌词库命中" in line or "歌词已就绪" in line:
                    self.last_lyrics_at = time.time()
                if "自动测速" in line:
                    self.issue("AUTO_RATE", line.split("INFO")[-1].strip(), "INFO", 600)
            if "歌词语种不符" in line:
                self.issue("LANG_MISMATCH", line.split("INFO")[-1].strip(), "INFO", 120)
            if re.search(r"未识别到（连续第 (\d+) 次）", line):
                n = int(re.search(r"连续第 (\d+) 次", line).group(1))
                if n >= 6:
                    self.issue("RECOGNIZE_FAIL", f"连续 {n} 次没识别出来（可能没声音/回环卡住/认不出）", "WARN", 900)
            if ("ERROR" in line or "Traceback" in line or "异常" in line) \
                    and not any(x in line for x in ("timed out", "Musixmatch", "Megalobiz", "Read timeout")):
                self.issue("LOG_ERROR", line.strip()[:300], "WARN", 600)

        # 卡死：程序在跑，但两分半没有任何识别/歌词事件
        now = time.time()
        last = max(self.last_event_at, self.started)
        if now - last > 150 and now - self.stall_warned_at > 900:
            self.stall_warned_at = now
            self.issue("NO_EVENT",
                       f"已 {int(now-last)} 秒没有任何识别/歌词事件，最近一条：{self.last_event_desc or '（启动后还没有过）'}",
                       "WARN", 60)

    def check_pixels(self, win):
        """画面是否还在变：日志在跳但画面不动，就是“歌词卡住”。"""
        if not win or time.time() - self.shot_at < 40:
            return
        self.shot_at = time.time()
        try:
            from PySide6.QtGui import QGuiApplication
            app = QGuiApplication.instance() or QGuiApplication([])
            x, y, w, h = win["rect"]
            scr = QGuiApplication.primaryScreen()
            pm = scr.grabWindow(0, x, y, w, h)
            img = pm.toImage()
            digest = hashlib.md5(bytes(img.constBits())).hexdigest()
        except Exception:
            return
        has_lyrics = time.time() - self.last_lyrics_at < 900
        rec_recent = time.time() - self.last_rec_at < 90
        if has_lyrics and rec_recent and digest == self.last_shot_hash:
            self.issue("PIXEL_STUCK",
                       f"画面连续 40 秒一个字都没变，但 {int(time.time()-self.last_event_at)} 秒前还在识别"
                       f"（当前歌：{self.last_song or '未知'}）", "WARN", 300)
        self.last_shot_hash = digest

    # -------------------------------------------------- 报告
    def _win_desc(self, win):
        if not win:
            return "未见"
        x, y, w, h = win["rect"]
        mons = monitors()
        idx = screen_index(x + w // 2, y + h // 2, mons)
        tag = ""
        if 0 <= idx < len(mons):
            l, t, r, b = mons[idx]["rect"]
            tag = f"（{'主屏' if mons[idx]['primary'] else '扩展屏'} {r-l}×{b-t}）"
        return f"屏 {idx}{tag}，窗口 {w}×{h}px，位置 ({x}, {y})"

    def write_report(self, alive, win):
        now = datetime.now()
        up = int(time.time() - self.started)
        issues = []
        try:
            with open(ISSUES, encoding="utf-8") as f:
                issues = [json.loads(x) for x in f if x.strip()]
        except Exception:
            pass
        recent = issues[-30:]
        cnt: dict[str, int] = {}
        for it in issues:
            cnt[it["kind"]] = cnt.get(it["kind"], 0) + 1
        lines = [
            "# LyricEcho · 自检报告",
            "",
            f"- 生成时间：{now:%Y-%m-%d %H:%M:%S}",
            f"- 自检启动：{datetime.fromtimestamp(self.started):%Y-%m-%d %H:%M:%S}（随程序拉起）",
            f"- 本次监控时长：{up // 3600} 小时 {up % 3600 // 60} 分",
            f"- 程序状态：{'运行中（PID ' + ', '.join(str(p['ProcessId']) for p in alive) + '）' if alive else '**没在运行**'}",
            f"- 悬浮窗：{self._win_desc(win)}",
            f"- 最近识别：{self.last_song or '（还没有）'}",
            f"- 最近事件：{self.last_event_desc or '（还没有）'}",
            f"- 识别事件累计：{self.events} 次",
            "",
            "## 问题统计",
        ]
        if cnt:
            for k, v in sorted(cnt.items(), key=lambda x: -x[1]):
                lines.append(f"- {k}：{v} 次")
        else:
            lines.append("- 暂无问题")
        lines += ["", "## 最近问题（最多 30 条）", ""]
        if recent:
            lines.append("| 时间 | 级别 | 类型 | 详情 |")
            lines.append("|---|---|---|---|")
            for it in recent:
                d = str(it["detail"]).replace("\n", "<br>").replace("|", "\\|")[:400]
                lines.append(f"| {it['time']} | {it['level']} | {it['kind']} | {d} |")
        else:
            lines.append("（无）")
        lines += ["", "## 最近日志（末尾 40 行）", "", "```"]
        lines += tail(LOG_PATH, 40)
        lines += ["```", ""]
        try:
            REPORT.write_text("\n".join(lines), encoding="utf-8")
        except Exception:
            pass

    def loop_once(self):
        if time.time() - self.procs_at > 12:
            self.refresh_procs()
        alive = self.check_processes()
        win = self.check_window(alive)
        self.check_log()
        self.check_pixels(win)
        self.write_report(alive, win)
        try:
            HEARTBEAT.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S} alive\n", encoding="utf-8")
        except Exception:
            pass

    def run(self):
        self.refresh_procs()
        self.issue("SELFCHECK_START", "自检开始（随程序启动）", "INFO", 5)
        while not self.exit_flag:
            try:
                self.loop_once()
            except Exception as e:      # 自检自己不能死
                self.issue("SELFCHECK_ERROR", f"{type(e).__name__}: {e}", "ERROR", 300)
            time.sleep(self.interval)


def _launch_app() -> None:
    """用 pythonw 无黑框拉起 app.py（自检 --restart 自动恢复用）。"""
    exe = sys.executable or ""
    pyw = exe.replace("python.exe", "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = exe
    flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW
    subprocess.Popen([pyw, str(APP_DIR / "app.py")], cwd=str(APP_DIR),
                     creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def _pid_alive(pid: int) -> bool:
    """判断进程是否还活着：直接用 Win32 API，不再调用 tasklist。

    pythonw 本身没有控制台，而 tasklist.exe 是控制台程序：每调一次 Windows
    就新建一个黑框（一闪一闪的元凶，5 秒一次）。OpenProcess 是纯 API 调用，
    零子进程、零窗口。
    """
    if not pid:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    h = None
    try:
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        code = wt.DWORD(0)
        if not kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
            return True          # 拿不到退出码就当活着，宁可不误报“程序挂了”
        return code.value == STILL_ACTIVE
    except Exception:
        return False
    finally:
        try:
            if h:
                kernel32.CloseHandle(h)
        except Exception:
            pass


def acquire_lock(app_pid: int = 0) -> bool:
    """原子占锁：抢到才跑，抢不到说明已经有一份在记录（venv 的 stub 进程不算）。"""
    try:
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {app_pid}".encode())
        os.close(fd)
        return True
    except FileExistsError:
        pass
    except OSError:
        return True
    try:
        pid = int(LOCK.read_text("utf-8").strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if pid and pid != os.getpid() and _pid_alive(pid):
        return False
    try:
        LOCK.write_text(f"{os.getpid()} {app_pid}", encoding="utf-8")
    except OSError:
        pass
    return True


def already_running() -> bool:
    """已有自检在跑就安静退出，避免多份自检互相覆盖报告。"""
    try:
        pid = int((LOCK.read_text("utf-8").split() or ["0"])[0])
    except (OSError, ValueError, IndexError):
        return False
    return bool(pid) and pid != os.getpid() and _pid_alive(pid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=5)
    ap.add_argument("--restart", action="store_true", help="程序退出时自动拉起")
    ap.add_argument("--stop-once", action="store_true", help="只跑一轮（体检）")
    ap.add_argument("--app-pid", type=int, default=0, help="由程序启动时传入，仅用于记录")
    args = ap.parse_args()
    if not args.stop_once and not acquire_lock(args.app_pid):
        return
    sc = SelfCheck(interval=args.interval, restart=args.restart, app_pid=args.app_pid)
    if args.stop_once:
        sc.loop_once()
        print(f"报告已写入：{REPORT}")
        return
    sc.run()
    try:
        if (LOCK.read_text("utf-8").split() or [""])[0] == str(os.getpid()):
            LOCK.unlink()
    except OSError:
        pass


if __name__ == "__main__":
    main()
