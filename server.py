# -*- coding: utf-8 -*-
"""
server.py —— 本特竹短视频 App 的替代解析后端（零第三方依赖）

同时兼容 App 里已有的三条调用契约，做到「换 host 即可用、APK 无需再改字段」：

  1. GET  /basic-api/btz.api.paidapi.jike.get?url=<分享链接>
     -> {"code":200,"data":{"url":"<mp4>","photo":"<封面>","pics":[]}}
        对应 MJiKeShiPinBean（App 第一跳，命中即止）

  2. GET  /basic-api/btz.api.paidapi.eeapi.get?url=<分享链接>
     -> 同上（App 原第二通道）

  3. POST /api/video/url       form: url=<链接>   header: token
     -> {"code":200,"data":{"type":1,"video_url":"<mp4>","cover_url":"<封面>"}}
        对应 CleanWaterZhuBean（ALAPI 契约，App 第三通道）

  另附：
  GET  /health                 -> 健康检查 + 当前上游配置
  POST /parse  {"url":"..."}   -> 统一结构（第三方/自测用）
  GET  /parse?url=...          -> 同上

环境变量：
  PORT           监听端口，默认 8000
  API_TOKEN      若非空，则第 3 条契约与 /parse 需带 token（header 或 ?token=）
  UPSTREAM_URL   上游解析服务地址；含 {url} 时按模板替换，否则直接拼在末尾
  UPSTREAM_TOKEN 上游 token（同时以 token / Authorization: Bearer 发送）
  HTTP_TIMEOUT   单次请求超时，默认 20 秒
"""
import json
import os
import re
import sys
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import extract  # noqa: E402

PORT = int(os.environ.get("PORT", "8000"))
API_TOKEN = os.environ.get("API_TOKEN", "").strip()
VERSION = "1.0.0"

Jike_RE = re.compile(r"^/basic-api/btz\.api\.paidapi\.(jike|eeapi)\.get$")


def log(msg):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def jike_body(r, code=200, msg=""):
    """MJiKeShiPinBean 契约"""
    if code != 200:
        return {"code": code, "msg": msg or "解析失败", "data": None}
    return {
        "code": 200,
        "msg": "success",
        "data": {
            "url": r.get("video_url", ""),
            "photo": r.get("cover_url", ""),
            "pics": r.get("images", []),
            "title": r.get("title", ""),
            "author": r.get("author", ""),
        },
    }


def alapi_body(r, code=200, msg=""):
    """CleanWaterZhuBean / ALAPI 契约"""
    if code != 200:
        return {"code": code, "message": msg or "解析失败", "data": None}
    return {
        "code": 200,
        "message": "success",
        "data": {
            "type": 1 if r.get("type") == "video" else 2,
            "video_url": r.get("video_url", ""),
            "cover_url": r.get("cover_url", ""),
            "images": r.get("images", []),
            "title": r.get("title", ""),
            "author": r.get("author", ""),
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "btz-parse/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log("%s %s" % (self.address_string(), fmt % args))

    # ---------------- 工具

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "token,Authorization,Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _query(self):
        p = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))
        return p.path.rstrip("/") or "/", q

    def _form(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        ctype = (self.headers.get("Content-Type") or "").lower()
        text = raw.decode("utf-8", "ignore")
        if "json" in ctype:
            try:
                return json.loads(text or "{}")
            except Exception:
                return {}
        return dict(urllib.parse.parse_qsl(text, keep_blank_values=True))

    def _auth_ok(self, q):
        if not API_TOKEN:
            return True
        got = (self.headers.get("token") or q.get("token") or "").strip()
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
        return got == API_TOKEN

    # ---------------- 路由

    def do_OPTIONS(self):
        self._send(200, {"ok": True})

    def do_GET(self):
        path, q = self._query()
        try:
            if path == "/health" or path == "/":
                return self._send(200, {
                    "ok": True, "version": VERSION, "time": int(time.time()),
                    "upstream": bool(extract.UPSTREAM_URL),
                    "auth": bool(API_TOKEN),
                })
            if Jike_RE.match(path):
                return self._serve_jike(q.get("url", ""))
            if path == "/parse":
                if not self._auth_ok(q):
                    return self._send(401, {"code": 401, "msg": "token 无效"})
                return self._serve_parse(q.get("url", ""))
            return self._send(404, {"code": 404, "msg": "not found", "path": path})
        except Exception:
            log(traceback.format_exc())
            return self._send(500, {"code": 500, "msg": "internal error"})

    def do_POST(self):
        path, q = self._query()
        try:
            if path == "/api/video/url":
                if not self._auth_ok(q):
                    return self._send(200, alapi_body(None, 10002, "token秘钥错误"))
                f = self._form()
                return self._serve_alapi(f.get("url", ""))
            if path == "/parse":
                if not self._auth_ok(q):
                    return self._send(401, {"code": 401, "msg": "token 无效"})
                f = self._form()
                return self._serve_parse(f.get("url", ""))
            return self._send(404, {"code": 404, "msg": "not found", "path": path})
        except Exception:
            log(traceback.format_exc())
            return self._send(500, {"code": 500, "msg": "internal error"})

    # ---------------- 业务

    def _run(self, url):
        if not url:
            raise ValueError("缺少 url 参数")
        t0 = time.time()
        try:
            r = extract.extract(url)
            log("OK %-14s %.2fs %s" % (r.get("source"), time.time() - t0, url[:70]))
            return r, None
        except LookupError as e:
            log("FAIL %.2fs %s | %s" % (time.time() - t0, url[:70], e))
            return None, str(e)
        except Exception as e:
            log("ERR  %s %s" % (type(e).__name__, url[:70]))
            return None, "%s: %s" % (type(e).__name__, e)

    def _serve_jike(self, url):
        r, err = self._run(url)
        if not r:
            return self._send(200, jike_body(None, 201, err))
        self._send(200, jike_body(r))

    def _serve_alapi(self, url):
        r, err = self._run(url)
        if not r:
            return self._send(200, alapi_body(None, 201, err))
        self._send(200, alapi_body(r))

    def _serve_parse(self, url):
        r, err = self._run(url)
        if not r:
            return self._send(200, {"code": 201, "msg": err, "data": None})
        self._send(200, {"code": 200, "msg": "success", "data": r})


def main():
    log("btz-parse %s 启动 -> 0.0.0.0:%d" % (VERSION, PORT))
    log("UPSTREAM_URL=%s  API_TOKEN=%s  HTTP_TIMEOUT=%s" % (
        extract.UPSTREAM_URL or "(未配置)",
        "已启用" if API_TOKEN else "(关闭)",
        extract.TIMEOUT))
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")


if __name__ == "__main__":
    main()
