# 部署速查（3 分钟拿到一个公网地址）

目标：拿到形如 `https://xxxx.onrender.com` 的地址，然后跑一条命令出包。

> 仓库已转为 **public**，镜像 `ghcr.io/mozart0008/btz-parse:latest` **匿名可拉**，下面的部署不再需要任何 GitHub 授权或 registry 凭证。

---

## 方案零：本机 / VPS 直接跑公开镜像（30 秒）

```bash
docker pull ghcr.io/mozart0008/btz-parse:latest
docker run -d --name btz-parse -p 8000:8000 \
  -e DOUYIN_UIFID=<你的UIFID> \
  --restart unless-stopped \
  ghcr.io/mozart0008/btz-parse:latest

curl -s http://127.0.0.1:8000/health
```

匿名拉取自查（不传任何凭证，应返回 200）：

```bash
TOK=$(curl -s "https://ghcr.io/token?scope=repository:mozart0008/btz-parse:pull&service=ghcr.io" | python -c "import json,sys;print(json.load(sys.stdin)['token'])")
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOK" \
  -H 'Accept: application/vnd.oci.image.index.v1+json' \
  https://ghcr.io/v2/mozart0008/btz-parse/manifests/latest
```

---

## 方案一：Render（免费档，最省事）

1. 打开 https://dashboard.render.com/ → 右上 `New` → `Web Service`
2. 二选一：
   - **推荐：`Deploy an existing image`** → 填 `ghcr.io/mozart0008/btz-parse:latest`（公开镜像，Render 无需任何凭证）
   - 或 `Build and deploy from a Git repository` → 选 `mozart0008/btz-parse`（仓库已 public，无需授权）
3. 表单只改这几项：
   - **Runtime**：`Docker`（选仓库时自动识别 `Dockerfile`）
   - **Region**：`Singapore`
   - **Instance Type**：`Free`
4. 加环境变量（`Environment` 页签）：

   | Key | Value |
   |---|---|
   | `DOUYIN_UIFID` | 见下方「怎么拿 UIFID」 |
   | `UPSTREAM_URL` | 可选，留空则只用本地签名链 |
   | `API_TOKEN` | 可选；填了之后 `/parse` 需要带 token |
   | `HTTP_TIMEOUT` | `20` |

5. `Create Web Service`，等 2~3 分钟，日志出现
   `btz-parse 1.0.0 启动 -> 0.0.0.0:8000` 即成功。
6. 页面顶部会给出地址，形如 `https://btz-parse-abcd.onrender.com`。

> 免费档 15 分钟无请求会休眠，首次请求要冷启动 ~30 秒。
> 客户端第一次点提取会感觉"卡"，第二次就正常；也可以各平台加一个定时探活（`GET /health`）保活。

---

## 方案二：Fly.io

```bash
fly launch --copy-config --name btz-parse
fly secrets set DOUYIN_UIFID=<你的UIFID>
fly deploy
fly open
```

`fly.toml` 已配好 `auto_stop_machines = "suspend"`，冷启动更快。

---

## 方案三：自己的 VPS / 家里电脑 + 公网映射

```bash
docker run -d --name btz-parse -p 8000:8000 \
  -e DOUYIN_UIFID=<你的UIFID> \
  --restart unless-stopped \
  ghcr.io/mozart0008/btz-parse:latest
```

没有公网 IP 的话，用 `cloudflared tunnel --url http://127.0.0.1:8000` 拿一个临时域名（每次重启会变，适合先验证）。

---

## 方案四：本机裸跑（不推荐给手机用）

```bash
cd parse-server
PORT=8000 python server.py
```

手机访问不了 `127.0.0.1`，只能本机自测。

---

## 怎么拿 UIFID

抖音 2026 年的公开接口要四样：`ttwid` / `a_bogus` / `x-secsdk-web-signature` / `UIFID`。
前三样服务端能自己算，`UIFID` 只能由真实浏览器签发。

1. Chrome 打开 https://www.douyin.com ，随便点开一个视频，让它播两秒
2. `F12` → `Application`（应用）→ 左侧 `Storage → Cookies → https://www.douyin.com`
3. 找到 `UIFID_TEMP`（没有就找 `UIFID`），双击 Value，全选复制（通常 100+ 字符）
4. 粘到部署平台的 `DOUYIN_UIFID`，重启服务

失效表现：日志出现 `403 Blocked by ArgusSecurityPlugin Uifid Not Found`，重新复制一个新值即可。

---

## 部署完自检

```bash
# 1. 探活
curl -s https://你的地址/health

# 2. B 站（不依赖任何凭证，必须通）
curl -s "https://你的地址/basic-api/btz.api.paidapi.jike.get?url=https%3A%2F%2Fwww.bilibili.com%2Fvideo%2FBV1GJ411x7h7" | head -c 300

# 3. 抖音（通了才有意义）
curl -s "https://你的地址/basic-api/btz.api.paidapi.jike.get?url=https%3A%2F%2Fwww.douyin.com%2Fvideo%2F7583346692204924160" | head -c 300
```

三项都返回 `"code":200` 且 `data.url` 非空，就可以出包：

```bash
bash apk-fix/deploy-and-build.sh https://你的地址
```

脚本会自动跑完上面三项 + alapi 契约 + 抖音真实解析，全过才出包，输出 APK 路径和 sha256。

---

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `/health` 502 | 还在构建 / 已休眠 | 等 30 秒重试 |
| B 站也失败 | 服务端出网被墙或超时 | 换 Singapore 区域；调大 `HTTP_TIMEOUT` |
| 抖音 403 `Uifid Not Found` | 没配 `DOUYIN_UIFID` | 见上 |
| 抖音 403 其他文案 | UIFID 过期 / 风控升级 | 换新 UIFID；或配 `UPSTREAM_URL` |
| `/parse` 返回 401 | 配了 `API_TOKEN` 但没带 | 加 header `token: <值>`（App 走 `/basic-api/*` 不受影响） |
