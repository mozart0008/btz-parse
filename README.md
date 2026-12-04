# btz-parse

「本特竹 短视频去水印」类 App 的替代解析后端。零第三方依赖（纯 Python 标准库），单文件即可跑，也可直接上 Docker。

原 App 的后端 `msc.bentezhu.cn/basic-api/*` 已整体下线（返回宝塔 404 页），解析接口全灭。本项目用同一套契约把那两个端点原地复活，**App 只需换 host，字段映射一行都不用改**。

## 兼容的契约

| 方法 | 路径 | 返回 | 对应客户端 Bean |
|---|---|---|---|
| GET | `/basic-api/btz.api.paidapi.jike.get?url=` | `{"code":200,"data":{"url","photo","pics":[]}}` | `MJiKeShiPinBean` |
| GET | `/basic-api/btz.api.paidapi.eeapi.get?url=` | 同上 | 同上 |
| POST | `/api/video/url`（form `url`，header `token`） | `{"code":200,"data":{"type":1,"video_url","cover_url"}}` | `CleanWaterZhuBean` / ALAPI |
| GET/POST | `/parse` | `{"code":200,"data":{type,video_url,cover_url,images,title,author,source}}` | 自测/第三方 |
| GET | `/health` | 运行状态与上游配置 | — |

失败时统一返回 `code != 200` 的 **JSON**（不再是 HTML），客户端 Gson 不会抛 `JsonSyntaxException`，只会走"解析失败"提示分支。

## 提取策略链

按顺序尝试，任一命中即返回：

1. `douyin-share` — iesdouyin 分享页 `_ROUTER_DATA`
2. `douyin-web` — `aweme/v1/web/aweme/detail/`（自建 ttwid cookie）
3. `douyin-signed` — **本地算 `a_bogus` + `x-secsdk-web-signature` 直连**，需配 `DOUYIN_UIFID`
4. `bilibili` — 公开 `view` + `playurl`（**长期稳定，实测可用**）
5. `upstream` — 转发到 `UPSTREAM_URL` 配置的上游并归一化
6. `og-meta` — 任意页面 `og:video` / `twitter:player:stream` / `.mp4` 兜底

### 抖音为什么要 UIFID

抖音 2026 年的公开接口同时校验四样东西：

| 凭证 | 本项目能否自产 | 说明 |
|---|---|---|
| `ttwid` | ✅ | `ttwid.bytedance.com/ttwid/union/register/` 直接签发 |
| `a_bogus` | ✅ | `vendor/abogus.py`，纯 Python，SM3 + RC4 自实现 |
| `x-secsdk-web-signature` | ✅ | `vendor/websign.py`，`md5(uifid_ts_SALT_query)` |
| `UIFID` | ❌ | 只能由真实浏览器会话签发 |

缺 UIFID 时接口返回 `403 Blocked by ArgusSecurityPlugin Uifid Not Found`。

**免费解法**：用 Chrome 打开 `https://www.douyin.com` 随便点开一个视频，F12 → Application → Cookies → `www.douyin.com`，复制 `UIFID_TEMP`（或 `UIFID`）的值，配成 `DOUYIN_UIFID`。服务端就能自己签名直连，不依赖任何付费上游。该值有效期较长，失效后换一个即可。

## 环境变量

| 变量 | 说明 |
|---|---|
| `PORT` | 监听端口，默认 `8000` |
| `API_TOKEN` | 非空时，`/api/video/url` 与 `/parse` 需带 `token` header 或 `?token=` |
| `UPSTREAM_URL` | 上游地址；含 `{url}` 时按模板替换，否则直接拼在末尾 |
| `UPSTREAM_TOKEN` | 上游 token（同时以 `token` 与 `Authorization: Bearer` 发送） |
| `DOUYIN_UIFID` | 抖音 `UIFID`/`UIFID_TEMP` cookie 值；配上后启用 `douyin-signed` 通道 |
| `HTTP_TIMEOUT` | 单次请求超时秒数，默认 `20` |

## 部署

### 本机 / 任意 VPS

```bash
PORT=8000 python3 server.py
```

### Docker

```bash
docker build -t btz-parse .
docker run -d --name btz-parse -p 8000:8000 \
  -e API_TOKEN=your-token \
  -e UPSTREAM_URL='https://upstream.example.com/api?url={url}' \
  btz-parse
```

### Render（免费额度，最快）

1. Fork / 导入本仓库到 Render
2. New → Web Service → 选 Docker
3. 填 `UPSTREAM_URL`、`UPSTREAM_TOKEN`（`API_TOKEN` 会自动生成）
4. 部署完成后拿到 `https://btz-parse-xxxx.onrender.com`

仓库自带 `render.yaml`，也可以直接 Blueprint 一键部署。

### Fly.io

```bash
fly launch --copy-config --name btz-parse
fly secrets set UPSTREAM_URL=... UPSTREAM_TOKEN=...
fly deploy
```

### GHCR 镜像（公开，可匿名拉取）

推送到 `main` 后，Actions 会自动构建并推送 `ghcr.io/mozart0008/btz-parse:latest`。**无需登录、无需 PAT，直接 pull**：

```bash
docker pull ghcr.io/mozart0008/btz-parse:latest

docker run -d --name btz-parse -p 8000:8000 \
  -e DOUYIN_UIFID=<你的UIFID> \
  ghcr.io/mozart0008/btz-parse:latest

# 校验匿名可用（不传任何凭证）
curl -s http://127.0.0.1:8000/health
```

也支持指定 commit 标签回滚：

```bash
docker pull ghcr.io/mozart0008/btz-parse:5c1e67b
```

> **重要机制（踩过的坑）**：GHCR 的容器包可见性**在包创建那一刻从仓库继承**，之后改仓库可见性不会回溯。
> 本包最初在 private 仓库下创建，仓库转 public 后仍匿名 401；必须**删包后重新推送**才会变成公开。
> 如果你 fork 本仓库自己发布镜像：先把仓库设为 public，再触发第一次 Actions 构建，包才会默认公开。
> 另外 `PATCH /user/packages/container/<name>` 在仓库关联型容器包上恒返回 404，别在这上面耗时间。

## 自测

```bash
curl -s "http://127.0.0.1:8000/health"

# B 站（无需任何 token，直接可用）
curl -s "http://127.0.0.1:8000/basic-api/btz.api.paidapi.jike.get?url=https%3A%2F%2Fwww.bilibili.com%2Fvideo%2FBV1GJ411x7h7" | head -c 300

# ALAPI 契约
curl -s -X POST "http://127.0.0.1:8000/api/video/url" \
     --data-urlencode "url=https://www.bilibili.com/video/BV1GJ411x7h7"

# 抖音（需 UPSTREAM_URL，未配置时返回 201 + 失败原因）
curl -s "http://127.0.0.1:8000/basic-api/btz.api.paidapi.jike.get?url=https%3A%2F%2Fv.douyin.com%2Fxxxxxx%2F"
```

## 给 APK 打补丁

本服务上线后，用 `apk-fix/build.sh` 的模式 B 把 App 里的死域名换成本服务地址：

```bash
bash build.sh B https://btz-parse-xxxx.onrender.com
# -> work/轻松会算-短视频提取修复版.apk
```

改动范围：`OkhttpUtil.getOkhttp0/getOkhttp1` 与 `OkhttpImageUtil.getOkhttp1` 里
`https://msc.bentezhu.cn/basic-api/btz.api.paidapi.{eeapi,jike}.get?url=` → 新 host，方法体不动。

或者模式 A 直接接 ALAPI：

```bash
bash build.sh A <ALAPI_TOKEN>
```
