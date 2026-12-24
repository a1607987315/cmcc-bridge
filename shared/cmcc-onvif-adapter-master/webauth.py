"""状态页访问鉴权：凭据解析、Cookie 会话、登录失败限流。

纯标准库、无外部依赖，可离线单测。设计原则：
- 默认开启鉴权，未登录不返回任何摄像头 / token / 日志信息；
- 凭据来自 BRIDGE_WEB_PASSWORD 或 BRIDGE_WEB_PASSWORD_FILE；都没有时自动生成
  随机密码并持久化到 password_file，既不留默认弱口令，也不会每次重启都换密码；
- 会话用服务端随机 token + HttpOnly Cookie，密码不进 Cookie、不进页面。
"""

import hashlib
import hmac
import os
import secrets
import string
import threading
import time

COOKIE_NAME = "cmcc_bridge_session"
DEFAULT_USER = "admin"
DEFAULT_SESSION_HOURS = 12.0
MAX_FAILURES = 5
FAIL_WINDOW_SEC = 60.0
# 去掉易混淆字符 0/O/1/l/I
_PASSWORD_CHARS = string.ascii_letters + string.digits
for _c in "0O1lI":
    _PASSWORD_CHARS = _PASSWORD_CHARS.replace(_c, "")


def _digest(text):
    """摘要后再常量时间比较，避免密码长度侧信道。"""
    return hashlib.sha256(str(text or "").encode("utf-8")).digest()


def _random_password(length=16):
    return "".join(secrets.choice(_PASSWORD_CHARS) for _ in range(length))


class WebAuth:
    """状态页登录态管理。enabled=False 时保留旧版「直接访问」行为。"""

    def __init__(self, *, user="", password=None, password_file="",
                 session_hours=DEFAULT_SESSION_HOURS, enabled=True):
        self.enabled = enabled
        self.user = (user or os.getenv("BRIDGE_WEB_USER", "")).strip() or DEFAULT_USER
        try:
            self.session_ttl = max(60.0, float(session_hours or DEFAULT_SESSION_HOURS) * 3600)
        except (TypeError, ValueError):
            self.session_ttl = DEFAULT_SESSION_HOURS * 3600
        self.password_file = password_file or os.getenv("BRIDGE_WEB_PASSWORD_FILE", "")
        self.password_source = ""
        self.generated_password = ""   # 仅自动生成时非空，便于启动日志提示（不打印用户自设密码）
        self._lock = threading.RLock()
        self._sessions = {}   # sid -> 过期时间戳
        self._failures = {}   # 客户端 IP -> (失败次数, 窗口起始时间)

        if password is None:
            env_pwd, pwd_label = os.getenv("BRIDGE_WEB_PASSWORD", ""), "环境变量 BRIDGE_WEB_PASSWORD"
        else:
            env_pwd, pwd_label = password or "", "显式传入密码"
        if env_pwd:
            self._password = env_pwd
            self.password_source = pwd_label
            return
        if self.password_file and os.path.isfile(self.password_file):
            try:
                with open(self.password_file, "r", encoding="utf-8") as f:
                    saved = f.read().strip()
                if saved:
                    self._password = saved
                    self.password_source = f"密码文件 {self.password_file}"
                    return
            except OSError as e:
                print(f"⚠ 状态页密码文件读取失败 {self.password_file}: {e}，将重新生成")
        self._password = _random_password()
        self.generated_password = self._password
        self.password_source = "自动生成"
        if self.password_file:
            self._save_password(self.password_file, self._password)
            self.password_source += f"（已保存到 {self.password_file}）"

    @staticmethod
    def _save_password(path, pwd):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(pwd + "\n")
        except OSError as e:
            print(f"⚠ 状态页密码文件写入失败 {path}: {e}（重启后会重新生成）")

    # ── 凭据校验 ─────────────────────────────────────────────
    def verify(self, user, password):
        ok_user = hmac.compare_digest(_digest(user), _digest(self.user))
        ok_pwd = hmac.compare_digest(_digest(password), _digest(self._password))
        return ok_user and ok_pwd

    # ── 登录失败限流（按来源 IP，防弱口令爆破）──────────────
    def allow_attempt(self, ip):
        with self._lock:
            count, first = self._failures.get(ip, (0, time.time()))
            if time.time() - first > FAIL_WINDOW_SEC:
                self._failures.pop(ip, None)
                return True
            return count < MAX_FAILURES

    def record_failure(self, ip):
        with self._lock:
            now = time.time()
            count, first = self._failures.get(ip, (0, now))
            if now - first > FAIL_WINDOW_SEC:
                count, first = 0, now
            self._failures[ip] = (count + 1, first)

    def clear_failures(self, ip):
        with self._lock:
            self._failures.pop(ip, None)

    # ── 会话管理 ─────────────────────────────────────────────
    def issue_session(self):
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._prune()
            self._sessions[sid] = time.time() + self.session_ttl
        return sid

    def valid_session(self, sid):
        if not sid:
            return False
        with self._lock:
            exp = self._sessions.get(sid)
            now = time.time()
            if not exp or exp <= now:
                self._sessions.pop(sid, None)
                return False
            self._sessions[sid] = now + self.session_ttl  # 滑动续期
            return True

    def revoke_session(self, sid):
        with self._lock:
            self._sessions.pop(sid, None)

    def _prune(self):
        now = time.time()
        for sid, exp in list(self._sessions.items()):
            if exp <= now:
                self._sessions.pop(sid, None)

    @staticmethod
    def session_from_cookie(cookie_header):
        for part in (cookie_header or "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == COOKIE_NAME:
                return value.strip()
        return ""
