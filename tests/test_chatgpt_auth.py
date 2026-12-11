"""ChatGPT 账号登录与套餐模式：伪造授权服务器、浏览器和流式接口，不发真实请求。

浏览器回调走真实的本地 127.0.0.1 监听；签名用下面这把仅供测试的 1024 位 RSA 密钥。
"""
import hashlib
import http.client
import io
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import javis.llm.openai_responses as resp_mod
from javis.auth import chatgpt as cg
from javis.llm import LLMError, create_provider
from javis.llm.base import Message
from javis.memory.curated import CuratedMemory
from javis.tools.agent_tools import memory_tool
from javis.tools.base import ToolContext, ToolRegistry

# 仅供测试的 RSA 密钥（不对应任何真实服务）
N = int("a676765ba0275fb2b2ea3369c21a0292980b214605a700cfda001d205b0c575472f6b5b0320bbbc9feeda0891a927c3935f00fe9"
        "0dde1367016e537098dccbcc00e0a9321b6e4e30136b81436691066794a71c682b6b2dec334850697f94509c88a71595a46f6d34b7"
        "edd5f06a0a413ea9e6cb4ee2f2b10bd0796850add2013f", 16)
D = int("d8b0dce1e95957fa076d580013ec47ed0c7f7090f64aaf83e304c2e59ba0350e79992e6a6ebb57795ba17999003e2ff7497f7736"
        "aa16acab29f1b42c9ed0cd78692e0ba044865a30d86e1779e26f5c05014a3bf87cdef93a0c55d5e9f07b9a4782a1c80b88b6c6bb1d"
        "299a673eb6b2a3319b1aa0ee69a321bb1985e3d3ee701", 16)
E = 65537
K = (N.bit_length() + 7) // 8
JWKS = {"keys": [{"kty": "RSA", "kid": "test-key", "alg": "RS256", "use": "sig",
                  "n": cg.b64url(N.to_bytes(K, "big")), "e": cg.b64url(E.to_bytes(3, "big"))}]}
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本地回调不走代理


def sign_jwt(claims: dict, kid: str = "test-key", alg: str = "RS256") -> str:
    header = cg.b64url(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    signing_input = f"{header}.{cg.b64url(json.dumps(claims).encode())}".encode()
    t = cg._SHA256_DIGEST_INFO + hashlib.sha256(signing_input).digest()
    em = b"\x00\x01" + b"\xff" * (K - len(t) - 3) + b"\x00" + t
    return f"{signing_input.decode()}.{cg.b64url(pow(int.from_bytes(em, 'big'), D, N).to_bytes(K, 'big'))}"


def id_claims(**over) -> dict:
    now = time.time()
    return {"iss": cg.ISSUER, "aud": "oaiapp_123", "sub": "user-1", "email": "tony@example.com",
            "iat": now, "exp": now + 3600, "nonce": "n0", **over}


class FakeBrowser:
    """扮演用户：打开授权链接 → 在授权页同意 → 浏览器跳回本地回调。"""

    def __init__(self, *, client_id="oaiapp_123", error=None, stray_first=False, stay_silent=False):
        self.client_id, self.error, self.stray_first, self.stay_silent = client_id, error, stray_first, stay_silent
        self.urls, self.params, self.pages = [], {}, []

    def _hit(self, redirect_uri: str, query: dict) -> None:
        with NO_PROXY.open(f"{redirect_uri}?{urllib.parse.urlencode(query)}", timeout=5) as r:
            self.pages.append(r.read().decode())

    def __call__(self, url: str) -> None:
        self.urls.append(url)
        self.params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if self.stay_silent:
            return
        q = self.params
        if self.stray_first:  # 别的页面伪造的回调：state 不对，必须被忽略
            self._hit(q["redirect_uri"], {"code": "EVIL", "state": "not-the-state", "client_id": "oaiapp_evil"})
        if self.error:
            self._hit(q["redirect_uri"], {"error": self.error, "state": q["state"]})
        else:
            self._hit(q["redirect_uri"], {"code": "CODE1", "state": q["state"], "client_id": self.client_id})


class FakeAuthServer:
    """扮演 auth.openai.com：签发令牌、刷新、撤销、JWKS、模型列表。"""

    def __init__(self, browser: FakeBrowser, *, scope: str = cg.SCOPES):
        self.browser, self.scope = browser, scope
        self.posts: list[tuple[str, dict]] = []
        self.refresh_error: cg.AuthError | None = None
        self.revoke_errors: list[cg.AuthError] = []
        self.generation = 1

    def post_form(self, url: str, fields: dict, timeout: float = 30) -> dict:
        self.posts.append((url, dict(fields)))
        if url == cg.REVOKE_URL:
            if self.revoke_errors:
                raise self.revoke_errors.pop(0)
            return {}
        if fields["grant_type"] == "authorization_code":
            token = sign_jwt(id_claims(aud=fields["client_id"], nonce=self.browser.params["nonce"]))
            return {"access_token": "AT1", "refresh_token": "RT1", "id_token": token, "token_type": "Bearer",
                    "expires_in": 3600, "scope": self.scope}
        if self.refresh_error:
            raise self.refresh_error
        self.generation += 1  # 每次刷新都轮换 refresh token
        return {"access_token": f"AT{self.generation}", "refresh_token": f"RT{self.generation}",
                "expires_in": 3600, "token_type": "Bearer"}

    def get_json(self, url: str, headers: dict | None = None, timeout: float = 30) -> dict:
        if url == cg.JWKS_URL:
            return JWKS
        assert url == f"{cg.RESOURCE}/models", url
        assert headers and headers["Authorization"].startswith("Bearer AT")
        return {"models": [  # 结构与真实的 /v1/models 一致：隐藏的排在前面，用来确认结果里可见的在前
            {"slug": "internal-x", "display_name": "x", "visibility": "hide",
             "upgrade": {"model": "gpt-6.2-sol", "migration_markdown": "retiring soon"}},
            {"slug": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "visibility": "list", "description": "Fast, go-to model.",
             "supported_reasoning_levels": [{"effort": "low", "description": "快"}, {"effort": "ultra"}, {"effort": "Not Valid"}, "low"],
             "default_reasoning_level": "low", "context_window": 500000},
            "not-a-model", {"display_name": "no slug"}]}


def make_auth(root: Path, browser: FakeBrowser | None = None, **kw) -> tuple[cg.ChatGPTAuth, FakeAuthServer]:
    auth = cg.ChatGPTAuth(root)
    server = FakeAuthServer(browser or FakeBrowser(), **kw)
    auth.post_form, auth.get_json = server.post_form, server.get_json
    return auth, server


def signed_in(root: Path, **over) -> cg.ChatGPTAuth:
    """直接写一份登录凭证（跳过浏览器）。"""
    auth = cg.get_auth(root)
    auth._write(auth.creds_path, {"client_id": "oaiapp_123", "subject": "user-1", "email": "tony@example.com",
                                  "access_token": "AT1", "refresh_token": "RT1", "expires_at": time.time() + 3600,
                                  "scopes": cg.SCOPES.split(), **over})
    return auth


class TokenPrimitivesTest(unittest.TestCase):
    def test_pkce_matches_rfc7636_example(self):
        self.assertEqual(cg.pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
                         "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        verifier, challenge = cg.pkce_pair()
        self.assertEqual(len(verifier), 43)
        self.assertEqual(challenge, cg.pkce_challenge(verifier))
        self.assertNotIn("=", challenge)

    def test_id_token_accepted_when_everything_matches(self):
        claims = cg.verify_id_token(sign_jwt(id_claims()), client_id="oaiapp_123", nonce="n0", jwks=JWKS)
        self.assertEqual(claims["sub"], "user-1")

    def test_id_token_rejections(self):
        good = sign_jwt(id_claims())
        header, payload, sig = good.split(".")
        forged = cg.b64url(json.dumps(id_claims(sub="attacker")).encode())
        cases = {
            "nonce": (good, {"nonce": "other"}),
            "aud": (good, {"client_id": "oaiapp_other"}),
            "tampered": (f"{header}.{forged}.{sig}", {}),
            "expired": (sign_jwt(id_claims(exp=time.time() - 3600)), {}),
            "iss": (sign_jwt(id_claims(iss="https://evil.example")), {}),
            "alg": (sign_jwt(id_claims(), alg="HS256"), {}),
            "kid": (sign_jwt(id_claims(), kid="unknown"), {}),
            "garbage": ("not-a-jwt", {}),
        }
        for name, (token, over) in cases.items():
            with self.subTest(name), self.assertRaises(cg.AuthError) as cm:
                cg.verify_id_token(token, **{"client_id": "oaiapp_123", "nonce": "n0", "jwks": JWKS, **over})
            self.assertEqual(cm.exception.code, "invalid_id_token")


class LoginFlowTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "auth"

    def tearDown(self):
        shutil.rmtree(self.dir.parent)

    def login(self, auth: cg.ChatGPTAuth, browser: FakeBrowser, **kw) -> dict:
        return auth.login(open_browser=browser, notify=lambda _m: None, timeout=kw.pop("timeout", 10), **kw)

    def test_first_login_registers_dynamic_client_and_stores_tokens_privately(self):
        browser = FakeBrowser()
        auth, server = make_auth(self.dir, browser)
        creds = self.login(auth, browser)
        q = browser.params
        self.assertEqual(q["client_id"], cg.DYNAMIC_CLIENT)
        self.assertEqual(q["agent_name_hint"], "Javis")
        self.assertEqual(q["response_type"], "code")
        self.assertRegex(q["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        self.assertEqual(q["scope"], cg.SCOPES)
        self.assertIn("scope=openid%20profile%20email", browser.urls[0])  # 空格编码成 %20
        self.assertEqual(q["resource"], cg.RESOURCE)
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertTrue(q["ext_agent_host_id"].startswith("urn:uuid:"))
        self.assertNotIn("id_token_hint", q)
        self.assertIn("已连接", browser.pages[-1])

        url, form = server.posts[0]
        self.assertEqual(url, cg.TOKEN_URL)
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["client_id"], "oaiapp_123")  # 用回调里签发的 client_id，不再用 dynamic_agent_client
        self.assertEqual(form["code"], "CODE1")
        self.assertEqual(form["redirect_uri"], q["redirect_uri"])
        self.assertEqual(form["resource"], cg.RESOURCE)
        self.assertEqual(cg.pkce_challenge(form["code_verifier"]), q["code_challenge"])
        self.assertNotIn("client_secret", form)

        self.assertEqual(creds["access_token"], "AT1")
        self.assertEqual(creds["refresh_token"], "RT1")
        self.assertEqual(creds["client_id"], "oaiapp_123")
        self.assertEqual(creds["subject"], "user-1")
        self.assertIn(cg.PLAN_SCOPE, creds["scopes"])
        self.assertAlmostEqual(creds["expires_at"], time.time() + 3600, delta=30)
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        for f in (auth.creds_path, auth.client_path, auth.host_path):
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600, f.name)
        self.assertEqual(auth.load()["access_token"], "AT1")
        self.assertEqual(auth.host_id(), q["ext_agent_host_id"])  # 主机 ID 持久化、不变
        self.assertEqual(auth.status()["email"], "tony@example.com")
        self.assertEqual([m["slug"] for m in auth.list_models()], ["gpt-6.2-sol"])

    def test_model_list_details_and_hidden_models(self):
        auth, _ = make_auth(self.dir)
        signed_in(self.dir)
        self.assertEqual(auth.list_models(), [{
            "slug": "gpt-6.2-sol", "name": "GPT-6.2 Sol", "description": "Fast, go-to model.", "hidden": False,
            "efforts": ["low", "ultra"], "default_effort": "low", "replaced_by": "", "context_window": 500000}])
        everything = auth.list_models(include_hidden=True)  # 设置界面用：官方隐藏的也列出，放在最后
        self.assertEqual([(m["slug"], m["hidden"], m["replaced_by"], m["efforts"]) for m in everything],
                         [("gpt-6.2-sol", False, "", ["low", "ultra"]), ("internal-x", True, "gpt-6.2-sol", [])])

    def test_reauth_reuses_issued_client_and_hints_account(self):
        browser = FakeBrowser()
        auth, _ = make_auth(self.dir, browser)
        first = self.login(auth, browser)
        host = browser.params["ext_agent_host_id"]
        self.login(auth, browser)
        q = browser.params
        self.assertEqual(q["client_id"], "oaiapp_123")
        self.assertNotIn("agent_name_hint", q)
        self.assertEqual(q["id_token_hint"], first["id_token"])
        self.assertEqual(q["ext_agent_host_id"], host)
        # 换账号：不带提示，重新动态注册
        self.login(auth, browser, switch_account=True)
        self.assertEqual(browser.params["client_id"], cg.DYNAMIC_CLIENT)
        self.assertNotIn("id_token_hint", browser.params)

    def test_callback_with_wrong_state_is_ignored(self):
        browser = FakeBrowser(stray_first=True)
        auth, server = make_auth(self.dir, browser)
        creds = self.login(auth, browser)
        self.assertIn("无效", browser.pages[0])
        self.assertEqual(server.posts[0][1]["code"], "CODE1")
        self.assertEqual(creds["client_id"], "oaiapp_123")

    def test_denied_authorization(self):
        browser = FakeBrowser(error="access_denied")
        auth, server = make_auth(self.dir, browser)
        with self.assertRaises(cg.AuthError) as cm:
            self.login(auth, browser)
        self.assertEqual(cm.exception.code, "access_denied")
        self.assertEqual(server.posts, [])
        self.assertIsNone(auth.load())

    def test_plan_scope_missing_keeps_client_but_no_tokens(self):
        browser = FakeBrowser()
        auth, _ = make_auth(self.dir, browser, scope="openid profile email offline_access")
        with self.assertRaises(cg.AuthError) as cm:
            self.login(auth, browser)
        self.assertEqual(cm.exception.code, "plan_scope_missing")
        self.assertIsNone(auth.load())
        self.assertEqual(json.loads(auth.client_path.read_text())["client_id"], "oaiapp_123")

    def test_timeout_when_browser_never_returns(self):
        auth, _ = make_auth(self.dir)
        with self.assertRaises(cg.AuthError) as cm:
            self.login(auth, FakeBrowser(stay_silent=True), timeout=0.3)
        self.assertEqual(cm.exception.code, "timeout")


class RefreshLogoutTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "auth"
        self.auth, self.server = make_auth(self.dir)
        self.auth._write(self.auth.creds_path, {"client_id": "oaiapp_123", "access_token": "AT1",
                                                "refresh_token": "RT1", "expires_at": time.time() - 10,
                                                "scopes": cg.SCOPES.split(), "email": "tony@example.com"})
        self.auth._write(self.auth.client_path, {"client_id": "oaiapp_123"})

    def tearDown(self):
        shutil.rmtree(self.dir.parent)

    def test_expired_access_token_is_refreshed_and_rotated(self):
        self.assertEqual(self.auth.access_token(), "AT2")
        url, form = self.server.posts[-1]
        self.assertEqual(url, cg.TOKEN_URL)
        self.assertEqual(form, {"grant_type": "refresh_token", "client_id": "oaiapp_123",
                                "refresh_token": "RT1", "resource": cg.RESOURCE})  # 不带 scope
        saved = self.auth.load()
        self.assertEqual(saved["refresh_token"], "RT2")  # 轮换后的 refresh token 立即保存
        self.assertEqual(self.auth.access_token(), "AT2")  # 还有效：不再刷新
        self.assertEqual(len(self.server.posts), 1)
        self.auth.refresh(force=True)
        self.assertEqual(self.server.posts[-1][1]["refresh_token"], "RT2")

    def test_terminal_refresh_error_clears_tokens_but_keeps_client(self):
        self.server.refresh_error = cg.AuthError("HTTP 400 invalid_grant", "invalid_grant")
        with self.assertRaises(cg.AuthError) as cm:
            self.auth.access_token()
        self.assertEqual(cm.exception.code, "invalid_grant")
        self.assertIn("python -m javis login", str(cm.exception))
        self.assertIsNone(self.auth.load())
        self.assertTrue(self.auth.client_path.exists())

    def test_transient_refresh_error_keeps_tokens(self):
        self.server.refresh_error = cg.AuthError("网络错误", "network")
        with self.assertRaises(cg.AuthError):
            self.auth.access_token()
        self.assertEqual(self.auth.load()["refresh_token"], "RT1")

    def test_logout_revokes_refresh_token(self):
        ok, _ = self.auth.logout()
        self.assertTrue(ok)
        self.assertEqual(self.server.posts[-1], (cg.REVOKE_URL, {"token": "RT1", "token_type_hint": "refresh_token",
                                                                 "client_id": "oaiapp_123"}))
        self.assertIsNone(self.auth.load())
        self.assertTrue(self.auth.client_path.exists())  # 签发的 client_id 留着，下次授权复用
        self.assertEqual(self.auth.logout()[1], "当前没有用 ChatGPT 账号登录")

    def test_logout_retries_then_reports_unconfirmed_revoke(self):
        self.server.revoke_errors = [cg.AuthError("x", "network"), cg.AuthError("y", "http_503"),
                                     cg.AuthError("z", "network")]
        with mock.patch.object(cg.time, "sleep") as sleep:
            ok, msg = self.auth.logout()
        self.assertFalse(ok)
        self.assertIn("ChatGPT 设置", msg)
        self.assertEqual(len([p for p in self.server.posts if p[0] == cg.REVOKE_URL]), 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0, 1, 3])
        self.assertIsNone(self.auth.load())  # 本机凭证无论如何都删掉

    def test_not_signed_in(self):
        self.auth.creds_path.unlink()
        with self.assertRaises(cg.AuthError) as cm:
            self.auth.access_token()
        self.assertEqual(cm.exception.code, "not_signed_in")


# ---- 套餐模式的模型调用 ---------------------------------------------------------------------
class _Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeStream:
    """替换 urlopen：按顺序返回 SSE 事件列表，或抛出给定的异常。"""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, req, timeout):
        self.calls.append({"url": req.full_url, "payload": json.loads(req.data),
                           "headers": {k.lower(): v for k, v in req.header_items()}})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return _Body(b"".join(b"event: x\ndata: " + json.dumps(e).encode() + b"\n\n" for e in r))


def http_error(status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(f"{cg.RESOURCE}/responses", status, "err", http.client.HTTPMessage(),
                                  io.BytesIO(json.dumps(body).encode()))


def events(*items, status="completed"):
    evs = [{"type": "response.created", "response": {"status": "in_progress"}}]
    evs += [{"type": "response.output_item.done", "output_index": i, "item": it} for i, it in enumerate(items)]
    evs.append({"type": f"response.{status}", "response": {"status": status, "output": []}})
    return evs


def msg(text, phase="final_answer"):
    return {"type": "message", "role": "assistant", "phase": phase,
            "content": [{"type": "output_text", "text": text}]}


def fcall(cid, name, args):
    return {"type": "function_call", "call_id": cid, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}


class PlanProviderTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.auth = signed_in(self.dir / "auth")
        self.mem = CuratedMemory(self.dir / "mem")
        self.reg = ToolRegistry([memory_tool(self.mem)], web_search=True)
        self.ctx = ToolContext("cli", interactive=True, session_id="s1")
        self.p = self.provider()

    def provider(self, **over):
        return create_provider({"provider": "openai_responses", "model": "gpt-6.2-sol", "auth": "chatgpt",
                                "auth_dir": str(self.dir / "auth"), "effort": "medium", **over})

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_tool_loop_streams_with_plan_token_only(self):
        fake = FakeStream(
            events({"type": "reasoning", "encrypted_content": "enc"}, msg("我记一下。", "commentary"),
                   fcall("c1", "memory", {"target": "user", "action": "add", "content": "喜欢喝美式"})),
            events(msg("记住了，先生。")),
        )
        history = []
        with self.assertLogs(resp_mod.log, "WARNING"):  # 套餐只能走官方接口：中转地址被忽略并提示
            self.p = self.provider(base_url="https://relay.example/v1")
        with mock.patch.object(resp_mod, "urlopen", fake), mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-no"}):
            out = self.p.chat("你是 Javis", history, Message("user", "记住我喜欢美式"), self.reg, self.ctx)
        self.assertEqual(out, "记住了，先生。")
        self.assertEqual(self.mem.entries("user"), ["喜欢喝美式"])
        first, second = fake.calls
        self.assertEqual(first["url"], "https://api.openai.com/v1/responses")  # 不走中转 base_url
        self.assertEqual(first["headers"]["authorization"], "Bearer AT1")  # 用登录令牌，不用 API Key
        self.assertEqual(first["headers"]["accept"], "text/event-stream")
        body = first["payload"]
        self.assertIs(body["stream"], True)
        self.assertIs(body["store"], False)
        for key in resp_mod.PLAN_UNSUPPORTED:
            self.assertNotIn(key, body)
        self.assertEqual(body["input"][0], {"role": "developer", "content": "你是 Javis"})
        self.assertEqual(body["reasoning"], {"effort": "medium"})
        self.assertIn({"type": "web_search"}, body["tools"])
        kinds = [it.get("type") or it.get("role") for it in second["payload"]["input"]]
        self.assertEqual(kinds, ["developer", "user", "reasoning", "message", "function_call", "function_call_output"])

    def test_usage_limit_points_to_manage_usage(self):
        fake = FakeStream(http_error(429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                                     "message": "limit"}}))
        with mock.patch.object(resp_mod, "urlopen", fake), self.assertRaises(LLMError) as cm:
            self.p.complete("sys", [Message("user", "hi")])
        self.assertIn(cg.USAGE_URL, str(cm.exception))
        self.assertEqual(len(fake.calls), 1)  # 不重试、不换计费方式

    def test_detail_style_error_body(self):
        fake = FakeStream(http_error(403, {"detail": "subscription_sharing_user_not_eligible"}))
        with mock.patch.object(resp_mod, "urlopen", fake), self.assertRaises(LLMError) as cm:
            self.p.complete("sys", [Message("user", "hi")])
        self.assertIn("不能在第三方应用里使用套餐额度", str(cm.exception))

    def test_unauthorized_refreshes_once_then_retries(self):
        _, server = make_auth(self.dir / "unused")
        self.auth.post_form = server.post_form
        fake = FakeStream(http_error(401, {"error": {"code": "invalid_token", "message": "expired"}}),
                          events(msg("好的")))
        with mock.patch.object(resp_mod, "urlopen", fake):
            self.assertEqual(self.p.complete("sys", [Message("user", "hi")]), "好的")
        self.assertEqual([c["headers"]["authorization"] for c in fake.calls], ["Bearer AT1", "Bearer AT2"])
        self.assertEqual(self.auth.load()["refresh_token"], "RT2")

    def test_second_unauthorized_asks_to_login_again(self):
        _, server = make_auth(self.dir / "unused")
        self.auth.post_form = server.post_form
        err = {"error": {"code": "subscription_sharing_invalid_user", "message": "bad"}}
        fake = FakeStream(http_error(401, err), http_error(401, err))
        with mock.patch.object(resp_mod, "urlopen", fake), self.assertRaises(LLMError) as cm:
            self.p.complete("sys", [Message("user", "hi")])
        self.assertIn("python -m javis login", str(cm.exception))
        self.assertEqual(len(fake.calls), 2)

    def test_unavailable_backs_off_and_retries(self):
        fake = FakeStream(http_error(503, {"error": {"code": "subscription_sharing_usage_unavailable"}}),
                          events(msg("恢复了")))
        with mock.patch.object(resp_mod, "urlopen", fake), mock.patch.object(resp_mod.time, "sleep") as sleep:
            self.assertEqual(self.p.complete("sys", [Message("user", "hi")]), "恢复了")
        sleep.assert_called_once_with(resp_mod.PLAN_BACKOFF[0])

    def test_unsupported_web_search_is_dropped_and_retried(self):
        fake = FakeStream(
            http_error(400, {"error": {"code": "subscription_sharing_unsupported_capability", "param": "tools",
                                       "message": "web_search is not available"}}),
            events(msg("第一轮")), events(msg("第二轮")))
        with mock.patch.object(resp_mod, "urlopen", fake), self.assertLogs(resp_mod.log, "WARNING"):
            self.assertEqual(self.p.chat("sys", [], Message("user", "a"), self.reg, self.ctx), "第一轮")
            self.assertEqual(self.p.chat("sys", [], Message("user", "b"), self.reg, self.ctx), "第二轮")
        self.assertFalse(self.p.web_search)
        for c in fake.calls[1:]:
            self.assertNotIn({"type": "web_search"}, c["payload"]["tools"])
            self.assertTrue(any(t["type"] == "function" for t in c["payload"]["tools"]))

    def test_failed_and_truncated_streams_raise(self):
        failed = [{"type": "response.failed", "response": {"status": "failed", "error": {
            "code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}}]
        truncated = events(msg("半句"))[:-1]  # 没有 response.completed
        for name, evs, needle in [("failed", failed, cg.USAGE_URL), ("truncated", truncated, "中断")]:
            with self.subTest(name), mock.patch.object(resp_mod, "urlopen", FakeStream(evs)), \
                    self.assertRaises(LLMError) as cm:
                self.p.complete("sys", [Message("user", "hi")])
            self.assertIn(needle, str(cm.exception))

    def test_incomplete_response_is_returned_with_note(self):
        fake = FakeStream(events(msg("写到一半"), status="incomplete"))
        with mock.patch.object(resp_mod, "urlopen", fake):
            out = self.p.chat("sys", [], Message("user", "hi"), self.reg, self.ctx)
        self.assertIn("写到一半", out)
        self.assertIn("回复未完成", out)

    def test_not_signed_in_gives_login_hint(self):
        self.auth.creds_path.unlink()
        with mock.patch.object(resp_mod, "urlopen", FakeStream()), self.assertRaises(LLMError) as cm:
            self.p.complete("sys", [Message("user", "hi")])
        self.assertIn("python -m javis login", str(cm.exception))

    def test_unknown_auth_mode_rejected(self):
        with self.assertRaises(LLMError):
            create_provider({"provider": "openai_responses", "model": "m", "auth": "cookie"})


class SSEParserTest(unittest.TestCase):
    def test_multiline_comments_crlf_and_done(self):
        raw = [b": keep-alive\r\n", b"event: a\r\n", b'data: {"type":\r\n', b'data: "x"}\r\n', b"\r\n",
               b"data: not json\n", b"\n", b'data: {"type": "y"}\n', b"\n", b"data: [DONE]\n", b"\n",
               b'data: {"type": "tail"}']
        self.assertEqual([e["type"] for e in resp_mod.iter_sse(raw)], ["x", "y", "tail"])


class CLITest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = self.dir / "config.toml"
        self.cfg.write_text(f'[general]\ndata_dir = "{self.dir}"\n[llm]\nprovider = "openai_responses"\n'
                            f'auth = "chatgpt"\nmodel = "gpt-6.2-sol"\n')

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_cli(self, *argv) -> tuple[int, str]:
        from javis.__main__ import main
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict(os.environ, {"JAVIS_NO_KEYCHAIN": "1"}):  # 不读真实钥匙串
            code = main(["-c", str(self.cfg), *argv])
        return code, out.getvalue()

    def test_status_and_logout_without_login(self):
        self.assertEqual(self.run_cli("login", "--status"), (1, "还没有用 ChatGPT 账号登录：python -m javis login\n"))
        code, out = self.run_cli("logout")
        self.assertEqual(code, 0)
        self.assertIn("当前没有用 ChatGPT 账号登录", out)

    def test_logout_after_login_revokes(self):
        auth = signed_in(self.dir / "auth")
        _, server = make_auth(self.dir / "unused")
        auth.post_form = server.post_form
        code, out = self.run_cli("logout")
        self.assertEqual(code, 0)
        self.assertIn("撤销授权", out)
        self.assertEqual(server.posts[-1][0], cg.REVOKE_URL)
        self.assertFalse(auth.creds_path.exists())


if __name__ == "__main__":
    unittest.main()
