"""用 ChatGPT 账号登录（Sign in with ChatGPT · ChatGPT plan usage）。

按 OpenAI 面向开源 / 本地运行应用的官方文档实现：
https://developers.openai.com/siwc/token-sharing-open-source

- 浏览器 OAuth：授权码 + PKCE(S256) + state + nonce；回调 http://127.0.0.1:<随机端口>/auth/callback（必须是 127.0.0.1）；
- 首次登录用 client_id=dynamic_agent_client 动态注册，回调里返回签发的 client_id（oaiapp_...），保存后一直复用；
- ext_agent_host_id：每台机器生成一次 urn:uuid 并持久化，标识主机而不是用户；
- 校验 ID Token 的签名（RS256 / JWKS）、iss、aud、exp、nonce，并确认授予了 chatgpt.tokens.use.direct；
- 令牌：access 1 小时；refresh 30 天、每次刷新都会轮换；刷新在进程内（线程锁）和进程间（文件锁）都串行；
- 调用模型：POST https://api.openai.com/v1/responses，Bearer access_token，store=false + stream=true（见 llm/openai_responses.py）。

凭证保存在 ~/.javis/auth/（目录 0700、文件 0600、原子写入），不写进日志。
不复用 Codex / CC Switch 的登录态：那些令牌属于 Codex 自己的客户端、只用于 ChatGPT 内部接口，官方文档要求第三方应用不要这样做。
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import html
import http.server
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from ..net import urlopen

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "Javis"
CALLBACK_PATH = "/auth/callback"
USAGE_URL = "https://chatgpt.com/settings/usage"
REFRESH_MARGIN = 300  # access token 剩余不足 5 分钟就刷新
TERMINAL_REFRESH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                           "refresh_token_invalidated", "refresh_token_reused"}
HOST_ID_PREFIXES = ("urn:uuid:", "urn:ietf:params:oauth:jwk-thumbprint:", "did:key:")
USER_AGENT = "javis-desktop-agent"
NOT_SIGNED_IN = "还没有用 ChatGPT 账号登录：运行 python -m javis login"
# 界面规范要求的一次性提示（首次用套餐额度时显示，按钮文字 Got it）
WELCOME_TITLE = "You're using your ChatGPT plan"
WELCOME_BODY = ("Javis 现在用你的 ChatGPT 套餐额度调用模型，不按 API 用量另外计费。\n"
                "额度与 ChatGPT、Codex 等应用共用：Plus 有 5 小时用量上限，Pro 没有 5 小时上限。\n"
                f"随时可以在 Manage usage 查看用量：{USAGE_URL}")


class AuthError(Exception):
    """登录或令牌错误。code 是 OAuth 错误码（如 invalid_grant）或内部代码（如 timeout、network）。"""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


# ---- 编码与 PKCE ------------------------------------------------------------------------
def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pkce_challenge(verifier: str) -> str:
    return b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def pkce_pair() -> tuple[str, str]:
    verifier = b64url(secrets.token_bytes(32))  # 43 个字符
    return verifier, pkce_challenge(verifier)


# ---- ID Token 校验（纯标准库实现 RS256）--------------------------------------------------
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def rs256_verify(n: int, e: int, signing_input: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 + SHA-256 验签。"""
    k = (n.bit_length() + 7) // 8
    digest_info = _SHA256_DIGEST_INFO + hashlib.sha256(signing_input).digest()
    if len(signature) != k or k < len(digest_info) + 11:
        return False
    encoded = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
    expected = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
    return hmac.compare_digest(encoded, expected)


def decode_jwt(token: str) -> tuple[dict, dict, bytes, bytes]:
    try:
        header_b64, payload_b64, sig_b64 = token.split(".")
        header = json.loads(b64url_decode(header_b64))
        claims = json.loads(b64url_decode(payload_b64))
        return header, claims, f"{header_b64}.{payload_b64}".encode(), b64url_decode(sig_b64)
    except (ValueError, json.JSONDecodeError) as e:
        raise AuthError(f"ID Token 格式错误：{e}", "invalid_id_token") from e


def verify_id_token(token: str, *, client_id: str, nonce: str, jwks: dict,
                    now: float | None = None, leeway: float = 120) -> dict:
    header, claims, signing_input, signature = decode_jwt(token)
    if header.get("alg") != "RS256":
        raise AuthError(f"不支持的 ID Token 签名算法：{header.get('alg')}", "invalid_id_token")
    kid = header.get("kid")
    keys = [k for k in jwks.get("keys", []) if k.get("kty") == "RSA" and (kid is None or k.get("kid") == kid)]
    if not keys:
        raise AuthError("JWKS 里找不到对应的签名公钥", "invalid_id_token")
    if not any(rs256_verify(int.from_bytes(b64url_decode(k["n"]), "big"),
                            int.from_bytes(b64url_decode(k["e"]), "big"), signing_input, signature)
               for k in keys):
        raise AuthError("ID Token 签名校验失败", "invalid_id_token")
    now = time.time() if now is None else now
    aud = claims.get("aud")
    checks = [
        (claims.get("iss") == ISSUER, "签发方（iss）不正确"),
        (client_id in (aud if isinstance(aud, list) else [aud]), "受众（aud）与 client_id 不符"),
        (float(claims.get("exp") or 0) >= now - leeway, "已过期"),
        (hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()), "nonce 不匹配"),
        (bool(claims.get("sub")), "缺少 sub"),
    ]
    for ok, why in checks:
        if not ok:
            raise AuthError(f"ID Token 校验失败：{why}", "invalid_id_token")
    return claims


# ---- HTTP ---------------------------------------------------------------------------------
def _error_from_http(e: urllib.error.HTTPError) -> AuthError:
    try:
        raw = e.read().decode(errors="replace")
    finally:
        e.close()
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        body = None
    if not isinstance(body, dict):
        body = {}
    err = body.get("error")
    if isinstance(err, dict):
        code, desc = err.get("code") or "", err.get("message") or ""
    else:
        code, desc = err or "", body.get("error_description") or body.get("detail") or ""
    return AuthError(f"HTTP {e.code} {code}：{desc or raw[:200]}", code or f"http_{e.code}")


def _send(req: urllib.request.Request, timeout: float) -> dict:
    try:
        with urlopen(req, timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise _error_from_http(e) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AuthError(f"网络错误：{e}", "network") from e
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise AuthError("服务器返回的不是 JSON", "bad_response") from e


def _post_form(url: str, fields: dict, timeout: float = 30) -> dict:
    data = urllib.parse.urlencode({k: v for k, v in fields.items() if v is not None}).encode()
    return _send(urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": USER_AGENT}), timeout)


def _get_json(url: str, headers: dict | None = None, timeout: float = 30) -> dict:
    return _send(urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}), timeout)


def _short_text(value, limit: int = 300) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _reasoning_levels(value) -> list[str]:
    """模型列表里的 supported_reasoning_levels：字符串列表，或 [{"effort": "low", ...}] 这样的列表。"""
    levels: list[str] = []
    for item in value if isinstance(value, list) else []:
        effort = item.get("effort") if isinstance(item, dict) else item
        if (isinstance(effort, str) and 0 < len(effort) <= 20 and effort.islower()
                and effort.replace("_", "").isalpha() and effort not in levels):
            levels.append(effort)
    return levels


# ---- 本地回调 -------------------------------------------------------------------------------
_PAGE = ('<!doctype html><html lang="zh"><meta charset="utf-8"><title>Javis</title>'
         '<body style="font-family:-apple-system,sans-serif;text-align:center;padding-top:15vh">'
         "<h2>{title}</h2><p>{body}</p></body></html>")


class _CallbackServer:
    """回调监听：只接受 state 匹配的回调；不记录访问日志（URL 里带授权码）。"""

    def __init__(self, state: str, port: int = 0):
        self.state = state
        self.result: dict | None = None
        self.done = threading.Event()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                url = urllib.parse.urlsplit(self.path)
                if url.path != CALLBACK_PATH:
                    self.send_error(404)
                    return
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                valid = hmac.compare_digest(query.get("state", "").encode(), outer.state.encode())
                if valid and not outer.done.is_set():
                    outer.result = query
                    outer.done.set()
                if valid and "code" in query:
                    title, body = "已连接你的 ChatGPT 账号", "可以关闭这个页面，回到 Javis。"
                elif valid:
                    title, body = "登录没有完成", f"{query.get('error', '')} {query.get('error_description', '')}"
                else:
                    title, body = "无效的登录回调", "它不属于当前这次登录，已忽略。"
                page = _PAGE.format(title=html.escape(title), body=html.escape(body)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="javis-oauth-callback").start()

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"

    def wait(self, timeout: float, cancel: threading.Event | None = None) -> dict | None:
        deadline = time.monotonic() + timeout
        while not self.done.wait(min(0.5, max(0.0, deadline - time.monotonic()))):
            if (cancel is not None and cancel.is_set()) or time.monotonic() >= deadline:
                return None
        return self.result

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---- 登录状态 -------------------------------------------------------------------------------
class ChatGPTAuth:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser()
        self.creds_path = self.root / "chatgpt.json"  # 当前令牌
        self.client_path = self.root / "chatgpt_client.json"  # 签发的 client_id，退出后保留以便再次授权
        self.host_path = self.root / "host_id"
        self.lock_path = self.root / ".refresh.lock"
        self._lock = threading.Lock()
        self.post_form: Callable[..., dict] = _post_form  # 测试时可替换
        self.get_json: Callable[..., dict] = _get_json

    # ---- 存储 ----
    def _ensure_dir(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _write_text(self, path: Path, text: str) -> None:
        self._ensure_dir()
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".tmp-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _write(self, path: Path, data: dict) -> None:
        self._write_text(path, json.dumps(data, ensure_ascii=False, indent=2))

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    @contextmanager
    def _file_lock(self):
        self._ensure_dir()
        with open(self.lock_path, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def load(self) -> dict | None:
        return self._read(self.creds_path)

    def host_id(self) -> str:
        """主机 ID：首次登录前生成并持久化，此后保持不变（退出登录也不删）。"""
        try:
            hid = self.host_path.read_text().strip()
        except FileNotFoundError:
            hid = ""
        if not hid.startswith(HOST_ID_PREFIXES):
            hid = f"urn:uuid:{uuid.uuid4()}"
            self._write_text(self.host_path, hid + "\n")
        return hid

    def status(self) -> dict | None:
        creds = self.load()
        if not creds or not creds.get("access_token"):
            return None
        return {"email": creds.get("email", ""), "plan": PLAN_SCOPE in creds.get("scopes", []),
                "expires_at": creds.get("expires_at"), "refreshable": bool(creds.get("refresh_token"))}

    def first_welcome(self) -> bool:
        """界面规范：首次使用套餐额度时提示一次 "You're using your ChatGPT plan"，之后不再显示。"""
        marker = self.root / ".welcomed"
        if marker.exists():
            return False
        self._ensure_dir()
        marker.touch(mode=0o600)
        return True

    # ---- 登录 ----
    def login(self, *, open_browser: Callable[[str], object] = webbrowser.open,
              notify: Callable[[str], None] = print, timeout: float = 300,
              switch_account: bool = False, port: int = 0, cancel: threading.Event | None = None) -> dict:
        host_id = self.host_id()
        saved = {} if switch_account else (self._read(self.client_path) or {})
        client_id = saved.get("client_id") or DYNAMIC_CLIENT
        verifier, challenge = pkce_pair()
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        server = _CallbackServer(state, port)  # 先启动监听，再打开浏览器
        try:
            params = {"client_id": client_id, "response_type": "code", "redirect_uri": server.redirect_uri,
                      "scope": SCOPES, "resource": RESOURCE, "state": state, "nonce": nonce,
                      "code_challenge": challenge, "code_challenge_method": "S256", "ext_agent_host_id": host_id}
            if client_id == DYNAMIC_CLIENT:
                params["agent_name_hint"] = AGENT_NAME  # 只在首次动态注册时带
            elif saved.get("id_token"):
                params["id_token_hint"] = saved["id_token"]  # 跳过账号选择（过期的也可以）
            elif saved.get("email"):
                params["login_hint"] = saved["email"]
            url = f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}"
            notify(f"请在浏览器里完成「Continue with ChatGPT」授权。如果浏览器没有自动打开，请手动访问：\n{url}")
            open_browser(url)
            result = server.wait(timeout, cancel)
        finally:
            server.close()
        if result is None and cancel is not None and cancel.is_set():
            raise AuthError("已取消登录", "cancelled")
        if result is None:
            raise AuthError(f"等待浏览器授权超时（{int(timeout // 60)} 分钟）", "timeout")
        if result.get("error"):
            if result["error"] == "access_denied":
                raise AuthError("你在授权页取消了授权", "access_denied")
            raise AuthError(f"授权失败：{result['error']} {result.get('error_description', '')}".strip(),
                            result["error"])
        if not result.get("code"):
            raise AuthError("回调里没有授权码", "no_code")
        issued = result.get("client_id") or (client_id if client_id != DYNAMIC_CLIENT else "")
        if not issued:
            raise AuthError("回调里没有返回签发的 client_id", "no_client_id")
        tokens = self.post_form(TOKEN_URL, {"grant_type": "authorization_code", "client_id": issued,
                                            "code": result["code"], "code_verifier": verifier,
                                            "redirect_uri": server.redirect_uri, "resource": RESOURCE})
        id_token = tokens.get("id_token") or ""
        claims = verify_id_token(id_token, client_id=issued, nonce=nonce, jwks=self.get_json(JWKS_URL))
        scopes = (tokens.get("scope") or result.get("scope") or "").replace("+", " ").split()
        # 先保存签发的 client_id：即使这次没授予套餐权限，下次授权也要复用它
        self._write(self.client_path, {"client_id": issued, "subject": claims["sub"],
                                       "email": claims.get("email", ""), "id_token": id_token})
        if PLAN_SCOPE not in scopes:
            raise AuthError("已登录，但没有授予「使用 ChatGPT 套餐」权限（chatgpt.tokens.use.direct）。"
                            "重新运行 python -m javis login，在授权页同意即可。", "plan_scope_missing")
        if not tokens.get("access_token"):
            raise AuthError("令牌响应里没有 access_token", "no_access_token")
        now = time.time()
        creds = {"issuer": ISSUER, "subject": claims["sub"], "email": claims.get("email", ""),
                 "client_id": issued, "ext_agent_host_id": host_id, "id_token": id_token,
                 "access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token", ""),
                 "token_type": tokens.get("token_type", "Bearer"),
                 "expires_at": now + float(tokens.get("expires_in") or 3600),
                 "earliest_refresh_at": tokens.get("earliest_refresh_at"), "scopes": scopes, "saved_at": now}
        self._write(self.creds_path, creds)
        log.info("已用 ChatGPT 账号登录")
        return creds

    # ---- 令牌 ----
    @staticmethod
    def _expiring(creds: dict) -> bool:
        return time.time() >= float(creds.get("expires_at") or 0) - REFRESH_MARGIN

    def access_token(self) -> str:
        creds = self.load()
        if not creds or not creds.get("access_token"):
            raise AuthError(NOT_SIGNED_IN, "not_signed_in")
        if self._expiring(creds):
            creds = self.refresh()
        return creds["access_token"]

    def refresh(self, force: bool = False) -> dict:
        with self._lock, self._file_lock():
            creds = self.load()  # 拿到锁后重读：别的进程可能刚刷新过
            if not creds or not creds.get("access_token"):
                raise AuthError(NOT_SIGNED_IN, "not_signed_in")
            if not force and not self._expiring(creds):
                return creds
            if not creds.get("refresh_token"):
                raise AuthError("ChatGPT 登录已过期，请重新运行 python -m javis login", "no_refresh_token")
            try:
                tokens = self.post_form(TOKEN_URL, {"grant_type": "refresh_token", "client_id": creds["client_id"],
                                                    "refresh_token": creds["refresh_token"], "resource": RESOURCE})
            except AuthError as e:
                if e.code in TERMINAL_REFRESH_ERRORS:
                    self.creds_path.unlink(missing_ok=True)
                    raise AuthError("ChatGPT 登录已失效（可能在 ChatGPT 设置里断开了 Javis，或超过 30 天没用），"
                                    "请重新运行 python -m javis login", e.code) from e
                raise  # 网络等临时错误：保留凭证，下次再试
            if not tokens.get("access_token"):
                raise AuthError("刷新响应里没有 access_token", "no_access_token")
            now = time.time()
            creds.update(access_token=tokens["access_token"],
                         refresh_token=tokens.get("refresh_token") or creds["refresh_token"],
                         expires_at=now + float(tokens.get("expires_in") or 3600),
                         earliest_refresh_at=tokens.get("earliest_refresh_at"), saved_at=now)
            if tokens.get("scope"):
                creds["scopes"] = tokens["scope"].split()
            if tokens.get("id_token"):
                creds["id_token"] = tokens["id_token"]
            self._write(self.creds_path, creds)
            return creds

    def logout(self) -> tuple[bool, str]:
        creds = self.load()
        if not creds:
            return True, "当前没有用 ChatGPT 账号登录"
        revoked = not creds.get("refresh_token")
        for delay in (0, 1, 3):  # 网络错误或 5xx 时退避重试
            if revoked:
                break
            time.sleep(delay)
            try:
                self.post_form(REVOKE_URL, {"token": creds["refresh_token"], "token_type_hint": "refresh_token",
                                            "client_id": creds["client_id"]})
                revoked = True
            except AuthError as e:
                if e.code != "network" and not e.code.startswith("http_5"):
                    break
        self.creds_path.unlink(missing_ok=True)
        if revoked:
            return True, "已退出 ChatGPT 登录并撤销授权"
        return False, "已在本机退出，但没能确认撤销授权；可以在 ChatGPT 设置里断开 Javis 的连接"

    def list_models(self, include_hidden: bool = False) -> list[dict]:
        """当前账号能用的模型（/v1/models），保持官方顺序。

        默认只返回 visibility=list 的条目（官方选择器里展示的）；include_hidden=True 时把官方隐藏的
        （即将下线或有特定用途的）也带上，放在最后并标 hidden。每项带这个模型支持的思考深度和默认档位；
        即将下线的带 replaced_by（官方建议换成的模型）。"""
        data = self.get_json(f"{RESOURCE}/models", {"Authorization": f"Bearer {self.access_token()}"})
        rows = data.get("models") or data.get("data") or []
        models = []
        for m in rows:
            if not isinstance(m, dict):
                continue
            slug = _short_text(m.get("slug") or m.get("id"), 100)
            hidden = m.get("visibility", "list") != "list"
            if not slug or (hidden and not include_hidden):
                continue
            upgrade = m.get("upgrade") if isinstance(m.get("upgrade"), dict) else {}
            context = m.get("context_window")
            models.append({"slug": slug, "name": _short_text(m.get("display_name"), 100) or slug,
                           "description": _short_text(m.get("description")), "hidden": hidden,
                           "efforts": _reasoning_levels(m.get("supported_reasoning_levels")),
                           "default_effort": _short_text(m.get("default_reasoning_level"), 20),
                           "replaced_by": _short_text(upgrade.get("model"), 100),
                           "context_window": context if isinstance(context, int) and context > 0 else None})
        return sorted(models, key=lambda x: x["hidden"])  # 稳定排序：可见的在前，各自保持官方顺序


_instances: dict[str, ChatGPTAuth] = {}
_instances_lock = threading.Lock()


def get_auth(root: str | Path) -> ChatGPTAuth:
    """同一目录在进程内共用一个实例（共享刷新锁）。"""
    key = str(Path(root).expanduser().resolve())
    with _instances_lock:
        if key not in _instances:
            _instances[key] = ChatGPTAuth(Path(key))
        return _instances[key]
