# Ferry（多程下载器）

一个本地运行的桌面下载软件：**HTTP 多连接分段 + 多镜像并行 + HLS 流媒体 + BitTorrent/磁力 + RSS 自动追新**，四类任务共用一个界面、一套队列、一份限速。

界面是 Vue 3 单页应用，后端 Python（FastAPI + httpx + libtorrent + SQLite），桌面壳用 WebView2 原生窗口。默认只监听 `127.0.0.1`，不对外暴露端口。

---

## 一、四类任务

| 类型 | 干什么 | 关键实现 |
| --- | --- | --- |
| **直链 HTTP/HTTPS** | 多连接分段下载，支持断点续传、多镜像、校验 | 切片数 = 连接数 × 2，连接池抢片；每段独立文件；合并时流式算 SHA-256 |
| **HLS（m3u8）** | 把流媒体按分片抓下来、解密、无损拼接成单个文件 | 解析主/媒体播放列表、AES-128 解密、fMP4 init 段、多连接抓片 |
| **BT / 磁力** | 磁力链接、.torrent 网址或本地种子 | libtorrent 进程内会话，DHT + Tracker，完成后立即停止做种 |
| **RSS 订阅** | 定时检查订阅源，命中关键词自动建任务 | RSS 2.0 / Atom 解析，条目去重，首次只记基线 |

四类任务共享：并发队列、全局/单任务限速、暂停·继续·重试·删除、实时进度推送（2 次/秒）。

另有 **夸克网盘分享批量下载**：粘贴 `pan.quark.cn/s/...` 后直接展开文件夹、勾选文件/子目录批量加入下载队列；登录态可应用内扫码获取，也可复用自己 Edge/Chrome 的已登录会话。详见第十二节。

## 二、明确不做什么

这是通用下载器，不做也不打算做：

- 不绕过网盘会员限速、不破解付费内容、不绕过登录鉴权 / DRM / 加密链接；
- 不提供提取码爆破、Cookie 池或第三方账号共享；夸克只使用用户本人的登录态；
- 请只下载你有权访问的资源；`Cookie` / `Referer` 输入框用于**你自己账号**下的直链或网盘登录态。

所谓"加速"来自协议层：多连接分段、多镜像并行、失败自动换源、Range 续传、BT 分片并行；夸克分享下载会先转存到用户自己的夸克网盘，再通过官方下载直链交给本机 HTTP 分段引擎（能否分段取决于服务器 Range 支持）。

## 三、怎么运行

### 桌面版（推荐）

双击 **`dist\Ferry-Setup.exe`** 安装（写入 `%LOCALAPPDATA%\Programs\Ferry`，自动创建桌面/开始菜单快捷方式，并在系统"应用与功能"里注册卸载入口）。装完自动启动，数据在 `D://Ferry数据`，下载文件默认 `D://Ferry下载`。

免安装版：`dist\Ferry\Ferry.exe`（需与 `_internal` 文件夹同目录）。

### 源码运行

```bash
# 后端
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r server\requirements.txt

# 前端
cd web && npm install && npm run build

# 原生窗口
.venv\Scripts\python.exe desktop.py
# 或者只要浏览器界面
.venv\Scripts\python.exe server\run.py
```

### 重新打包 exe

```bash
.venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name "多程下载器" ^
  --icon app.ico --add-data "web/dist;web/dist" --paths server ^
  --collect-all webview --collect-all clr_loader --collect-all libtorrent ^
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto ^
  --hidden-import uvicorn.protocols.http.auto --hidden-import uvicorn.protocols.http.h11_impl ^
  --hidden-import uvicorn.protocols.websockets.auto --hidden-import uvicorn.lifespan.on ^
  --hidden-import pythonnet --hidden-import socksio --hidden-import app.main desktop.py
```

## 四、使用流程

1. 顶部粘链接（直链 / m3u8 / 磁力都行），回车解析；
2. 预览卡片显示类型、体积或分片数、可用镜像、建议连接数；
3. 多行粘贴时：**同名同体积**自动合并为多源，**不同文件**自动拆成多个任务；
4. 「更多选项」可改文件名、填 SHA-256、填 Referer/Cookie；
5. 点行看详情：直链/HLS 有分片进度图，BT 有种子/连接/上传；
6. 侧栏「订阅」里加 RSS 源，之后新条目自动进队列；
7. **夸克分享**：粘贴 `https://pan.quark.cn/s/...`（链接后带「提取码：xxxx」也会自动识别），回车解析——根目录只有一个文件夹时会自动展开；点击文件夹可继续进入，勾选文件/文件夹（或「全选当前」）后点「下载选中」，即可批量加入 Ferry 队列。首次使用先到「偏好设置 → 夸克网盘」点「一键登录夸克」用夸克 App 扫码，或在「浏览器 Cookie」中启用已登录的 Edge/Chrome（也可点「导入浏览器 Cookie」）。

## 五、目录结构

```
desktop.py              桌面入口：起服务 + 原生窗口
server/
  run.py                仅启动 HTTP 服务（开发用）
  app/
    main.py             应用装配、本地安全守卫、静态托管
    config.py           路径与默认配置（打包后自动切换数据目录）
    api/tasks.py        探测 / 建任务 / 暂停续传 / SSE
    api/subscriptions.py 订阅 CRUD + 立即检查
    api/settings.py     设置读写
    api/system.py       磁盘余量、打开文件、选择目录
    core/creator.py     链接类型识别 → 探测 → 落库
    core/probe.py       体积 / Range / 文件名 / 镜像速率
    core/segment.py     切片规划
    core/worker.py      单切片下载（续传 / 换源 / 退避）
    core/http_task.py   直链任务：下载 → 合并 → 校验
    core/hls.py         m3u8 解析、AES-128 解密
    core/hls_task.py    HLS 任务：抓片 → 解密 → 拼接
    core/torrent.py     libtorrent 会话管理
    core/torrent_task.py BT 任务
    core/feed.py        RSS/Atom 解析与关键词过滤
    core/engine.py      队列、并发、限速、订阅轮询、进度广播
    core/base_task.py   任务基类（状态机 / 速度 / 快照）
    store/               SQLite 仓储
web/                    Vue 3 + Vite 前端
```

## 六、实现要点

- **切片即文件**：每段写 `seg-00xx.bin`，断点续传用文件大小当偏移，天然一致（Windows 没有 `pwrite`，同一 fd 并发写不可靠）。
- **连接池抢片**：切片数 = 连接数 × 2，慢段不会拖住整条任务的尾速。
- **合并即校验**：顺序读切片同时喂哈希器，只读一遍盘。
- **原子落地**：先写 `.part` 成功再 `os.replace`，校验失败改名 `.corrupt`。
- **HLS 无损**：分片按序拼接，fMP4 自动补 init 段；AES-128 的 IV 缺省时按媒体序号推导。
- **BT 干净退出**：完成即暂停，不做长期做种；上传限速默认 500KB/s。
- **收尾永不致命**：临时切片清理吞掉一切异常，一个文件被占用不会让任务变成失败。
- **本地写保护**：写接口要求 `x-duocheng-client: 1` 自定义头，跨站页面无法驱动本机接口。

## 七、接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/probe` | 识别类型并探测（直链 / HLS / 磁力） |
| POST | `/api/tasks` | 创建任务 |
| GET | `/api/tasks` | 全量快照 |
| GET | `/api/events` | SSE 进度流 |
| GET | `/api/system/health` | 本机健康诊断（数据库、数据目录、后台循环与队列概况） |
| POST | `/api/tasks/{id}/pause\|resume\|cancel` | 状态控制 |
| DELETE | `/api/tasks/{id}?delete_file=true` | 删除任务 |
| GET/POST/PATCH/DELETE | `/api/subscriptions` | 订阅管理 |
| POST | `/api/subscriptions/{id}/check` | 立即检查一次 |
| GET/PATCH | `/api/settings` | 设置读写 |
| GET | `/api/quark/status` | 夸克登录态状态（已保存 Cookie / 浏览器复用） |
| POST | `/api/quark/login/qr` | 获取夸克扫码登录二维码（SVG data URL） |
| GET | `/api/quark/login/qr/{session_id}` | 轮询扫码状态，成功时自动保存 Cookie |
| POST | `/api/quark/login/import` | 从本机浏览器 Cookie 库导入夸克登录态 |
| POST | `/api/quark/logout` | 清除已保存的夸克登录态 |
| POST | `/api/quark/list` | 列出夸克分享目录（支持子目录 `pdir_fid`） |
| POST | `/api/quark/download` | 批量转存选中文件/文件夹并创建 Ferry 下载任务 |

## 八、自动更新

设置里可配置「更新源」（指向一个 manifest.json）。清单格式：

```json
{"version": "2.1.1", "url": "https://.../ferry-app.zip", "sha256": "可选", "notes": "更新说明"}
```

- 软件启动 12 秒后自动检查一次；也可在设置里手动「检查更新」；
- 发现新版本 → 下载（带进度与 SHA-256 校验）→ 「重启并更新」；
- 更新由一个 PowerShell 脚本完成（UTF-8 BOM，兼容中文路径）：等进程退出 → 覆盖安装目录 → 重新启动。

## 启动和下载故障排查

- Windows 打包版会在可用的 D、E、F、G 盘和 `%LOCALAPPDATA%` 下依次查找 `Ferry数据\duocheng.db`。找不到旧库时才选择可写目录。数据库放在移动盘时，可用 `FERRY_DATA_DIR` 指定数据文件夹，防止移除设备后误用其他库。
- 自选下载目录暂时不可用时，仍可打开偏好设置更换路径。磁盘空间不足时，先释放空间再重试。损坏的 HTTP 分片布局会重新规划，无法清理旧分片时会停止合并。
- `GET /api/system/health` 中的 `engine.invalid_settings` 列出使用默认值的异常设置名。重新保存相应字段可以修复。无法加载的任务会在 `engine.recent_errors` 中留下 `task-restore` 记录，原始任务仍保留在数据库中。
- `engine.http_client_ready` 为 `false` 时，请检查已保存的代理、系统代理及 `SSL_CERT_FILE` / `SSL_CERT_DIR`，修正后重新保存代理。共享 HTTP 客户端在此期间拒绝请求。此字段只说明连接池是否成功初始化，无法判断远端服务是否可达。

## 九、自动化测试

在项目根目录运行后端离线回归，添加 `-v` 可查看每个用例。运行器使用临时 SQLite、模拟网络和独立的临时下载目录，进程结束时清理测试数据。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tests\run_backend.py
```

`tests/` 下是可直接运行的验收与单元测试，不需要 pytest：

```bash
# 1) 纯函数与任务逻辑（约 1 秒）
.venv\Scripts\python.exe -m unittest discover -s tests -p unit_test.py -v

# 2) 后端端到端，使用临时数据库、随机回环端口和本地测试源，包含服务重启后续传
.venv\Scripts\python.exe tests\run_e2e.py

# 3) 界面验收：同样自起服务，Playwright + 完整 Chromium
.venv\Scripts\python.exe tests\run_ui.py

# 4) 已安装版本冒烟（需先启动安装版 Ferry）
set FERRY_EXPECT_VERSION=2.9.0
.venv\Scripts\python.exe tests\installed_smoke.py

# 5) 夸克模块离线单元测试（MockTransport，不联网、不需要账号）
.venv\Scripts\python.exe tests\quark_test.py -v
```

> 跑 2/3 前先退出已安装版 Ferry，避免 8899 端口被占用。测试运行器会自动设置
> `FERRY_TEST_ALLOW_LOCAL_URLS=1` 让后台订阅校验接受本地测试夹具；该开关默认关闭，正常运行时仍只允许公网地址。

覆盖范围：多连接下载与 SHA-256、无 Range 回退、失败重试、暂停续传、
全局限速（直链与 HLS）、HLS AES-128、排队任务暂停、RSS 基线去重、
更新清单/回退/sha256/zip-slip、文件名路径穿越、界面创建/暂停/删除/设置/更新/订阅。

> 说明：本机的 Playwright headless_shell 在受管控环境中无法启动，测试用
> `channel="chromium"` 的完整 Chromium 无头模式；BT 的本地 web seed 会被
> libtorrent 的 SSRF 防护拦截，因此 BT 用假引擎覆盖任务状态机。

## 十、已知边界

- 只支持 VOD 型 HLS，直播源（无 `EXT-X-ENDLIST`）会提示不支持；
- BT 需要网络允许 UDP/TCP 出站，内网环境下 DHT 可能拿不到元数据；
- 应用没有托盘常驻，关窗口即退出；
- 首次运行订阅只记录基线，不会把历史条目一次性全下。

## 十一、缓存位置

开发/构建缓存统一放在 **`D:\FerryCache`**，不再写 C 盘：

| 子目录 | 内容 |
| --- | --- |
| `pip` | pip 下载/构建缓存 |
| `npm` | npm / npx 缓存 |
| `playwright` | Playwright Chromium 浏览器 |
| `pyinstaller` | PyInstaller 构建缓存 |
| `temp` | 构建与测试临时文件 |

- `cache_env.cmd`、`cache_env.ps1`、`cache_env.py` 会设置
  `PIP_CACHE_DIR`、`npm_config_cache`、`PLAYWRIGHT_BROWSERS_PATH`、
  `PYINSTALLER_CONFIG_DIR` 以及构建期的 `TEMP/TMP`；
- `start.bat` 启动前会自动调用 `cache_env.cmd`；
- 这些变量同时写入了当前用户环境，新开的终端会自动生效；
- 原来的 C 盘路径已建立 **目录联接（Junction）** 指向 D 盘，
  即使某个工具不读环境变量，也不会再把缓存写回 C 盘；
- 软件运行缓存仍在 `D:\Ferry数据`（WebView2、数据库、任务切片），下载文件在 `D:\Ferry下载`。

手动运行测试或构建前，建议先执行：

```bat
call cache_env.cmd
```

或 PowerShell：

```powershell
. .\cache_env.ps1
```

## 十二、夸克网盘分享批量下载

### 登录（三选一，不需要手工抓 Cookie）

1. **一键登录夸克（推荐）**：偏好设置 → 夸克网盘 → 点「一键登录夸克」。应用调用夸克官方扫码登录接口，在设置面板里直接显示二维码；用夸克 App 扫码并确认后，自动换取并保存登录 Cookie（约 5 分钟内有效）。
2. **复用浏览器登录态**：先在 Edge / Chrome 等浏览器打开 `https://pan.quark.cn` 登录，然后在设置的「浏览器 Cookie」选择对应浏览器。没有单独保存 `quark_cookie` 时，解析/下载会自动读取该浏览器里 `quark.cn` 的 Cookie（读取时请先关闭浏览器，否则 Windows 会锁定 Cookie 数据库；也可在夸克网盘设置里点「导入浏览器 Cookie」立即保存）。
3. **cookies.txt 或手动填写**：原有 `Cookies 文件` / 「手动填写 Cookie」仍可用，优先级为：已保存的夸克 Cookie → cookies.txt → 浏览器 Cookie。

### 文件夹展开与批量下载

- 把分享链接粘贴到顶部输入框后回车（支持 `?pwd=xxxx`，也支持与「提取码：xxxx」一起复制的整段文字），解析面板会显示分享标题和当前目录的全部条目。
- 根目录只有一个文件夹时自动进入；点击文件夹图标可继续导航，顶部面包屑可返回上级。
- 勾选一个或多个文件；勾选文件夹会递归展开其全部子文件。点「全选当前」可一次选中当前目录全部条目，底部「每任务连接」可调 1–32 个连接。
- 点「下载选中」后，后端把选中文件转存到用户自己的夸克网盘根目录并换取官方直链，再以 `kind=http` 任务加入 Ferry 队列，复用分段并发、暂停/续传、全局限速与进度 SSE。批量任务创建后立即可在任务列表查看。
- 文件夹/条目上限单次 10000 个，较大目录会自动截断并提示。

### 说明与边界

- 下载直链由夸克官方接口下发，可能随时间过期；直链有效期与配额由夸克决定。
- 转存会把文件保存到你自己的夸克网盘根目录（同名文件由夸克自行去重/改名）；下载完成后可自行在网盘中清理。
- 夸克限制（如账号限速、会员权益）由服务端决定；Ferry 只使用标准多连接 Range 分段，不修改或绕过服务端限制。
- 扫码登录所需二维码使用纯 Python 的 `segno` 生成，已加入 `server/requirements.txt`，打包时随应用一起收集。
- 夸克登录、目录读取与转存遵循偏好设置里的代理（留空时自动识别系统代理或本地代理端口）。若提示连接超时，请先切换可用的代理节点，或在代理软件中把 `quark.cn` 设为直连后重试。
