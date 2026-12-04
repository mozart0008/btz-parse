# -*- coding: utf-8 -*-
"""
extract.py —— 短视频直链提取引擎（零第三方依赖）

策略链（按顺序尝试，任一命中即返回）：
  1. douyin_share   抖音 iesdouyin 分享页 _ROUTER_DATA
  2. douyin_web     抖音 web 详情接口（自建 ttwid cookie）
  3. bilibili       哔哩哔哩公开接口（view + playurl，稳定可长期用）
  4. og_video       任意页面 og:video / twitter:player:stream 兜底
  5. upstream       转发到 UPSTREAM_URL 配置的上游解析服务并归一化

统一返回：
  {"type":"video"|"images", "video_url":str, "cover_url":str,
   "images":[str], "title":str, "author":str, "source":str}
"""
import gzip
import http.cookiejar
import io
import json
import os
import random
import re
import socket
import ssl
import string
import urllib.error
import urllib.parse
import urllib.request
import zlib

UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_IOS = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
          "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
          "Mobile/15E148 Safari/604.1")
UA_ANDROID = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")

TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "20"))
UPSTREAM_URL = os.environ.get("UPSTREAM_URL", "").strip()
UPSTREAM_TOKEN = os.environ.get("UPSTREAM_TOKEN", "").strip()
# 抖音公开接口现在的门槛：ttwid / UIFID / a_bogus / x-secsdk-web-signature。
# 其中 UIFID 只能由真实浏览器会话签发 —— 从浏览器 cookie 里复制一个粘到环境变量，
# 服务端就能自己算 a_bogus 与 web 签名，不再依赖任何付费上游。
DOUYIN_UIFID = os.environ.get("DOUYIN_UIFID", "").strip()

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

SHORT_HOSTS = ("v.douyin.com", "v.kuaishou.com", "xhslink.com", "b23.tv", "t.cn")


def _decode_body(raw, headers):
    enc = (headers.get("Content-Encoding") or "").lower()
    try:
        if "gzip" in enc:
            raw = gzip.decompress(raw)
        elif "deflate" in enc:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    except Exception:
        pass
    ctype = (headers.get("Content-Type") or "").lower()
    m = re.search(r"charset=([\w-]+)", ctype)
    charset = m.group(1) if m else "utf-8"
    for cs in (charset, "utf-8", "gbk"):
        try:
            return raw.decode(cs)
        except Exception:
            continue
    return raw.decode("utf-8", "ignore")


def http_get(url, headers=None, timeout=None, allow_redirect=True):
    """返回 (status, final_url, text)。失败抛异常。"""
    h = {"User-Agent": UA_PC, "Accept-Language": "zh-CN,zh;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    opener = urllib.request.build_opener()
    if not allow_redirect:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect)
    opener.add_handler(urllib.request.HTTPSHandler(context=_CTX))
    try:
        r = opener.open(req, timeout=timeout or TIMEOUT)
        status, final = r.getcode(), r.geturl()
        raw = r.read()
        return status, final, _decode_body(raw, r.headers)
    except urllib.error.HTTPError as e:
        return e.code, url, _decode_body(e.read() or b"", e.headers)


def http_post(url, data, headers=None, timeout=None):
    h = {"User-Agent": UA_PC, "Content-Type": "application/x-www-form-urlencoded"}
    h.update(headers or {})
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers=h)
    try:
        r = urllib.request.urlopen(req, timeout=timeout or TIMEOUT, context=_CTX)
        return r.getcode(), _decode_body(r.read(), r.headers)
    except urllib.error.HTTPError as e:
        return e.code, _decode_body(e.read() or b"", e.headers)


def resolve_short(url):
    """短链跟随跳转拿真实地址（不下载正文）。"""
    host = urllib.parse.urlparse(url).netloc.lower()
    if not any(host.endswith(x) for x in SHORT_HOSTS):
        return url
    cur = url
    for _ in range(6):
        try:
            status, final, _ = http_get(cur, {"User-Agent": UA_IOS},
                                        timeout=15, allow_redirect=False)
        except Exception:
            break
        if status in (301, 302, 303, 307, 308):
            # 未跟随时 final 仍是原地址，需手动取 Location
            try:
                req = urllib.request.Request(cur, headers={"User-Agent": UA_IOS})
                r = urllib.request.urlopen(req, timeout=15, context=_CTX)
                return r.geturl()
            except urllib.error.HTTPError as e:
                loc = e.headers.get("Location")
                if not loc:
                    break
                cur = urllib.parse.urljoin(cur, loc)
                continue
            except Exception:
                break
        return final
    return cur


def _vid_from(url):
    m = re.search(r"/(?:video|note|share/video|share/note)/(\d{8,25})", url)
    if m:
        return m.group(1)
    m = re.search(r"[?&](?:aweme_id|item_id|modal_id)=(\d{8,25})", url)
    return m.group(1) if m else None


# ---------------------------------------------------------------- 抖音

def douyin_share(url):
    vid = _vid_from(url)
    if not vid:
        return None
    for host in ("www.iesdouyin.com", "www.douyin.com"):
        u = "https://%s/share/video/%s/" % (host, vid)
        try:
            status, _, h = http_get(u, {"User-Agent": UA_IOS, "Referer": "https://www.douyin.com/"})
        except Exception:
            continue
        if status != 200:
            continue
        m = re.search(r"_ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", h, re.S)
        if not m:
            continue
        try:
            d = json.loads(m.group(1))
        except Exception:
            continue
        ld = d.get("loaderData") or {}
        page = None
        for k, v in ld.items():
            if isinstance(v, dict) and ("videoInfoRes" in v or "video_(id)/page" in k or "note" in k):
                page = v
                break
        if not page:
            continue
        items = ((page.get("videoInfoRes") or {}).get("item_list") or [])
        if not items and isinstance(page.get("videoInfoRes"), dict) is False:
            items = []
        if not items:
            continue
        it = items[0]
        video = it.get("video") or {}
        play = video.get("play_addr") or {}
        urls = play.get("url_list") or []
        if not urls:
            uris = play.get("uri") or ""
            if uris:
                urls = ["https://aweme.snssdk.com/aweme/v1/play/?video_id=%s&ratio=1080p&line=0" % uris]
        cover = ((video.get("cover") or {}).get("url_list") or
                 (video.get("origin_cover") or {}).get("url_list") or [""])
        images = []
        for im in (it.get("images") or []):
            u2 = (im.get("url_list") or [""])[0]
            if u2:
                images.append(u2)
        if not urls and not images:
            continue
        return {
            "type": "images" if images and not urls else "video",
            "video_url": urls[0] if urls else "",
            "cover_url": cover[0] if cover else "",
            "images": images,
            "title": (it.get("desc") or "").strip(),
            "author": ((it.get("author") or {}).get("nickname") or "").strip(),
            "source": "douyin-share",
        }
    return None


def douyin_web(url):
    vid = _vid_from(url)
    if not vid:
        return None
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.add_handler(urllib.request.HTTPSHandler(context=_CTX))
    hdr = {"User-Agent": UA_PC, "Accept": "text/html,application/xhtml+xml",
           "Accept-Language": "zh-CN,zh;q=0.9"}
    try:
        opener.open(urllib.request.Request("https://www.douyin.com/", headers=hdr), timeout=15)
        opener.open(urllib.request.Request("https://www.douyin.com/discover", headers=hdr), timeout=15)
    except Exception:
        pass
    api = ("https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=%s"
           "&device_platform=webapp&aid=6383&channel=channel_pc_web&pc_client_type=1"
           "&version_code=190500&version_name=19.5.0&cookie_enabled=true"
           "&screen_width=1920&screen_height=1080&browser_language=zh-CN"
           "&browser_platform=Win32&browser_name=Chrome&browser_version=131.0.0.0"
           "&platform=PC&downlink=10&effective_type=4g&round_trip_time=50") % vid
    try:
        r = opener.open(urllib.request.Request(api, headers={
            "User-Agent": UA_PC, "Referer": "https://www.douyin.com/"}), timeout=15)
        body = r.read().decode("utf-8", "ignore")
    except Exception:
        return None
    try:
        d = json.loads(body)
    except Exception:
        return None
    detail = d.get("aweme_detail") or {}
    if not detail:
        return None
    video = detail.get("video") or {}
    play = video.get("play_addr") or {}
    urls = [u for u in (play.get("url_list") or []) if u]
    cover = ((video.get("cover") or {}).get("url_list") or [""])
    images = [((im.get("url_list") or [""])[0]) for im in (detail.get("images") or [])]
    images = [x for x in images if x]
    if not urls and not images:
        return None
    return {
        "type": "images" if images and not urls else "video",
        "video_url": urls[0] if urls else "",
        "cover_url": cover[0] if cover else "",
        "images": images,
        "title": (detail.get("desc") or "").strip(),
        "author": ((detail.get("author") or {}).get("nickname") or "").strip(),
        "source": "douyin-web",
    }


def douyin_signed(url):
    """用 DOUYIN_UIFID + a_bogus + x-secsdk-web-signature 直连详情接口。

    缺 UIFID 时直接跳过（抖音只对持票请求放行，403 文案：
    "Blocked by ArgusSecurityPlugin Uifid Not Found"）。
    """
    if not DOUYIN_UIFID:
        return None
    vid = _vid_from(url)
    if not vid:
        return None
    try:
        from .vendor.abogus import ABogus
        from .vendor import websign
    except Exception:
        try:
            from vendor.abogus import ABogus  # 以脚本方式运行时
            from vendor import websign
        except Exception:
            return None

    ms = "".join(random.choices(string.ascii_letters + string.digits + "-_", k=107))
    pairs = [
        ("device_platform", "webapp"), ("aid", "6383"), ("channel", "channel_pc_web"),
        ("aweme_id", vid), ("pc_client_type", "1"), ("version_code", "190500"),
        ("version_name", "19.5.0"), ("cookie_enabled", "true"),
        ("screen_width", "1920"), ("screen_height", "1080"),
        ("browser_language", "zh-CN"), ("browser_platform", "Win32"),
        ("browser_name", "Chrome"), ("browser_version", "131.0.0.0"),
        ("browser_online", "true"), ("engine_name", "Blink"),
        ("engine_version", "131.0.0.0"), ("os_name", "Windows"), ("os_version", "10"),
        ("cpu_core_num", "8"), ("device_memory", "8"), ("platform", "PC"),
        ("downlink", "10"), ("effective_type", "4g"), ("round_trip_time", "50"),
        ("webid", "7500000000000000000"), ("msToken", ms),
    ]
    base = websign.encode_pairs(pairs)
    ab = ABogus(UA_PC).get_value(base)
    q, sig, extra = websign.sign(pairs + [("a_bogus", ab)], DOUYIN_UIFID)

    hdr = {
        "User-Agent": UA_PC,
        "Referer": "https://www.douyin.com/video/%s" % vid,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    hdr.update(extra)
    try:
        status, _, body = http_get(
            "https://www.douyin.com/aweme/v1/web/aweme/detail/?" + q, hdr, timeout=20)
    except Exception:
        return None
    try:
        d = json.loads(body)
    except Exception:
        return None
    detail = d.get("aweme_detail") or {}
    if not detail:
        return None
    video = detail.get("video") or {}
    play = video.get("play_addr") or {}
    urls = [u for u in (play.get("url_list") or []) if u]
    cover = ((video.get("cover") or {}).get("url_list") or [""])
    images = [((im.get("url_list") or [""])[0]) for im in (detail.get("images") or [])]
    images = [x for x in images if x]
    if not urls and not images:
        return None
    return {
        "type": "images" if images and not urls else "video",
        "video_url": urls[0] if urls else "",
        "cover_url": cover[0] if cover else "",
        "images": images,
        "title": (detail.get("desc") or "").strip(),
        "author": ((detail.get("author") or {}).get("nickname") or "").strip(),
        "source": "douyin-signed",
    }


# ---------------------------------------------------------------- 哔哩哔哩

def bilibili(url):
    m = re.search(r"(BV[0-9A-Za-z]{10})", url)
    bvid = m.group(1) if m else None
    m2 = re.search(r"av(\d+)", url)
    if not bvid and not m2:
        return None
    q = ("bvid=" + bvid) if bvid else ("aid=" + m2.group(1))
    try:
        status, _, body = http_get(
            "https://api.bilibili.com/x/web-interface/view?" + q,
            {"User-Agent": UA_PC, "Referer": "https://www.bilibili.com/"})
    except Exception:
        return None
    if status != 200:
        return None
    try:
        d = json.loads(body)
    except Exception:
        return None
    v = d.get("data") or {}
    if not v:
        return None
    pages = v.get("pages") or [{}]
    cid = pages[0].get("cid")
    play = ("https://api.bilibili.com/x/player/playurl?%s&cid=%s&qn=80&fnval=16"
            "&fourk=1" % (q, cid))
    try:
        _, _, pb = http_get(play, {"User-Agent": UA_PC,
                                   "Referer": "https://www.bilibili.com/video/%s/" % (bvid or "")})
        pd = json.loads(pb).get("data") or {}
    except Exception:
        pd = {}
    dash = (pd.get("dash") or {}).get("video") or []
    if dash:
        dash.sort(key=lambda x: (x.get("height") or 0), reverse=True)
        video_url = dash[0].get("baseUrl") or dash[0].get("base_url") or ""
    else:
        video_url = (pd.get("durl") or [{}])[0].get("url", "")
    if not video_url:
        return None
    return {
        "type": "video",
        "video_url": video_url,
        "cover_url": v.get("pic", ""),
        "images": [],
        "title": v.get("title", ""),
        "author": ((v.get("owner") or {}).get("name") or ""),
        "source": "bilibili",
    }


# ---------------------------------------------------------------- 通用兜底

def og_video(url):
    try:
        status, final, h = http_get(url, {"User-Agent": UA_PC,
                                          "Accept": "text/html,application/xhtml+xml"})
    except Exception:
        return None
    if status != 200 or not h:
        return None
    pats = [
        r'<meta[^>]+property=["\']og:video(?::url|:secure_url)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:video',
        r'<meta[^>]+name=["\']twitter:player:stream["\'][^>]+content=["\']([^"\']+)',
        r'"playAddr"\s*:\s*"([^"]+)"',
        r'"video_url"\s*:\s*"([^"]+)"',
        r'"play_url"\s*:\s*"([^"]+)"',
        r'"(https?://[^"]+?\.mp4[^"]*)"',
    ]
    video_url = ""
    for p in pats:
        m = re.search(p, h, re.I)
        if m:
            video_url = m.group(1).replace("\\u002F", "/").replace("\\/", "/")
            break
    if not video_url:
        return None
    ct = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', h)
    tt = re.search(r"<title>(.*?)</title>", h, re.S)
    return {
        "type": "video",
        "video_url": video_url,
        "cover_url": ct.group(1) if ct else "",
        "images": [],
        "title": (tt.group(1).strip() if tt else ""),
        "author": "",
        "source": "og-meta",
    }


# ---------------------------------------------------------------- 上游代理

def _pick(d, keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.startswith("http"):
            return v
        if isinstance(v, list) and v and isinstance(v[0], str) and v[0].startswith("http"):
            return v[0]
    return ""


def normalize_upstream(d):
    """把各种上游返回结构归一化为统一结果。"""
    if not isinstance(d, dict):
        return None
    body = d
    for wrapper in ("data", "result", "info"):
        if isinstance(d.get(wrapper), dict):
            body = d[wrapper]
            if wrapper == "data" and isinstance(body.get("data"), dict):
                body = body["data"]
            break
    if not body:
        return None

    video_url = _pick(body, ["video_url", "url", "play", "playUrl", "videoUrl",
                             "video", "mp4", "mp4_url", "downurl", "down_url",
                             "hd", "wm_video_url", "nwm_video_url"])
    cover = _pick(body, ["cover_url", "photo", "cover", "pic", "poster",
                         "origin_cover", "thumb", "image"])
    imgs = []
    for k in ("images", "pics", "imgs", "image_list", "urls"):
        v = body.get(k)
        if isinstance(v, list):
            imgs = [x for x in v if isinstance(x, str) and x.startswith("http")]
            if imgs:
                break
    if isinstance(body.get("video"), dict):
        vv = body["video"]
        video_url = video_url or _pick(vv, ["url", "url_list", "play_addr", "src"])
        cover = cover or _pick(vv, ["cover", "cover_url"])
    if not video_url and not imgs:
        return None
    t = body.get("type")
    is_img = bool(imgs) and not video_url
    return {
        "type": "images" if is_img else "video",
        "video_url": video_url,
        "cover_url": cover,
        "images": imgs,
        "title": (body.get("title") or body.get("desc") or ""),
        "author": (body.get("author") or body.get("nickname") or ""),
        "source": "upstream",
    }


def upstream(url):
    if not UPSTREAM_URL:
        return None
    tpl = UPSTREAM_URL
    if "{url}" in tpl:
        target = tpl.replace("{url}", urllib.parse.quote(url, safe=""))
    else:
        target = tpl + urllib.parse.quote(url, safe="")
    hdr = {"User-Agent": UA_PC}
    if UPSTREAM_TOKEN:
        hdr["token"] = UPSTREAM_TOKEN
        hdr["Authorization"] = "Bearer " + UPSTREAM_TOKEN
    for method in ("GET", "POST"):
        try:
            if method == "GET":
                status, _, body = http_get(target, hdr)
            else:
                status, body = http_post(target, {"url": url, "token": UPSTREAM_TOKEN}, hdr)
        except Exception:
            continue
        if status != 200 or not body:
            continue
        try:
            d = json.loads(body)
        except Exception:
            continue
        r = normalize_upstream(d)
        if r:
            return r
    return None


# ---------------------------------------------------------------- 主入口

CHAIN = [
    ("douyin-share", douyin_share),
    ("douyin-web", douyin_web),
    ("douyin-signed", douyin_signed),
    ("bilibili", bilibili),
    ("upstream", upstream),
    ("og-meta", og_video),
]


def extract(url, only=None):
    url = (url or "").strip()
    if not url:
        raise ValueError("url 为空")
    if not re.match(r"^https?://", url):
        url = "https://" + url
    # 先把分享文案里的链接抠出来
    m = re.search(r"https?://[^\s\u4e00-\u9fa5]+", url)
    if m:
        url = m.group(0)
    url = resolve_short(url)

    errors = []
    for name, fn in CHAIN:
        if only and name not in only:
            continue
        try:
            r = fn(url)
        except Exception as e:
            errors.append("%s: %s" % (name, type(e).__name__))
            continue
        if r and (r.get("video_url") or r.get("images")):
            r["input"] = url
            return r
        errors.append("%s: empty" % name)
    raise LookupError("全部通道失败 -> " + "; ".join(errors))
