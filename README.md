# 直播录制器（抖音 / 快手 / 小红书 / 视频号；录屏 / 逐字稿 / 话术拆轮）

当前版本 **v1.1.0**（见 `recorder/__init__.py` 的 `APP_VERSION`，改动列表在 [`更新记录.md`](更新记录.md)）。

两个版本：**标准版**（本仓库全功能，安装包 `播记直播录制器_标准版_1.1.0.exe`）和 **简易版**（`播记直播录制器_简易版_1.1.0.exe`：只支持抖音直播间、只录视频[标清 540p / 高清 720p]或音频、只做纯转写，不带语音模型首次转写自动下载，独立输出目录与端口 8898）。

对标"小绿点"那类第三方录屏软件，但走的是自己能改的路子：**自动盯开播 → 蓝光直录 → 逐字稿 → 按你话术库的口径拆轮**。

区别有三点：

1. 不截屏，走**直播源流拷贝**，画质是原画（FULL_HD1 蓝光），不吃显卡也不掉帧。
2. 全是命令行 + 文件，没有客户端、没有卡密，出问题能自己改。
3. 产物直接对齐《话术库》技能：`raw_话术库.json` 可以 `lib.py import` 进库。

---

## 一、桌面版怎么用

### 直接跑源码（Windows / macOS / Linux 都行）

```bash
pip3 install -r requirements.txt
python3 app.py            # Windows 双击 启动.bat，mac/linux 跑 ./run.sh
```

会自动弹出浏览器界面（默认 `http://127.0.0.1:8899`），界面有三个页签：

| 页签 | 干什么 |
|---|---|
| 概览 | 每个直播间一张卡：在播/录制中、标题、在线人数、已录体积、转写进度；可一键开始/停止 |
| 场次 | 所有录制记录，点「查看」看话术成稿、逐字稿、精转校订；可补跑转写 / 精转 |
| 设置 | 分「基本 / 录制与文件 / 转写 / 提醒」四组：模型、精转 Key、开播/收工事件推送、时段等 |
| （管理） | 直播间增删改在概览页底部折叠块「管理直播间」，单独设模式、清晰度、时段 |

### 打包成 exe（在 Windows 上双击 `打包成exe.bat`）

脚本会做四件事：装依赖 → 装 Chromium → PyInstaller 打包 → 把 `config`、浏览器、ffmpeg 一起拷进输出目录。产物：

```
dist\播记直播录制器\
├── 播记直播录制器.exe     ← 双击即用，会自动开界面
├── config\anchors.yaml    ← 配置就在这，随时可改
├── bin\ffmpeg.exe         ← 需要自己放（下载地址见 使用说明.txt）
├── ms-playwright\         ← 内置 Chromium，用户机器不用另装
└── output\                ← 录制产物
```

几点必须知道：

- **PyInstaller 不能跨平台**，Windows 的 exe 只能在 Windows 上打；这台云主机打出来的 exe 在 Windows 上跑不了，所以给你的是「一键打包脚本 + 免安装源码版」。
- `ffmpeg.exe` 因为版权/体积原因没有打进包，放进 `bin\` 即可（程序优先读它）。
- 模型不打进包，第一次转写自动下载到 `data\models`，只下一次。
- 打包体积大概 300–500MB，主要是 Chromium + ctranslate2。

---

## 二、跑起来（三步，命令行版）

```bash
# 1. 依赖（ffmpeg 必须系统装，其余 pip）
sudo apt install -y ffmpeg        # 已装可跳过
pip3 install -r requirements.txt

# 2. 填直播间：config/anchors.yaml
#    rid 就是 live.douyin.com/<这串数字>，也能直接贴链接

# 3. 自检 + 开工
python3 run.py doctor             # 看 ffmpeg/浏览器/转写/连通性
python3 run.py monitor            # 常驻盯盘
```

破解版软件常见的"装不上/被拦截"在这里不存在，但有两个坑要提前知道：

- `av` 必须锁在 **12–13.x**。新版 av 删了 `metadata_errors` 参数，faster-whisper 会直接崩，已写进 requirements。
- 云主机 IP 比住宅宽带更容易吃风控。逻辑验证在云上做没问题，长期跑建议挪到自己电脑或家里宽带的机器。

---

## 三、命令行版命令

| 命令 | 用途 |
|---|---|
| `python3 run.py doctor` | 自检环境 + 打印每个直播间的在播状态与清晰度档位 |
| `python3 run.py check` | 一次性查谁在播，JSON 输出 |
| `python3 run.py record <rid/链接> --minutes 30 [--audio]` | 临时录一个间，`0` 表示录到下播 |
| `python3 run.py monitor` | 常驻监控配置里所有直播间，常驻建议 `nohup` |
| `python3 run.py process <场次目录>` | 对已录文件补跑转写 + 拆轮 |
| `python3 run.py panel --port 8899` | 起监控面板，手机浏览器也能看 |

长期跑：

```bash
nohup python3 run.py monitor > logs/monitor.log 2>&1 &
```

### 只录音频：扒话术最省的一条路

扒话术不需要画面，`record_mode: audio` 只取音轨（`-vn -c:a copy`），实测对比：

| 模式 | 1 分钟体积 | 2 小时场 | 转写 / 拆轮 |
|---|---|---|---|
| `video`（蓝光原画） | 约 44 MB | 5–6 GB | 一样 |
| `audio`（仅音轨） | 约 1.1 MB | 130 MB 左右 | 一样 |

音频是原码率 AAC（48kHz 立体声），不被重采样，转写、拆轮、`raw_话术库.json` 全流程一致。开关三处：

```yaml
defaults:
  record_mode: audio          # 全局默认只录音频
anchors:
  - name: 竞品A
    rid: 123456789012
    mode: video               # 单间覆盖，需要看画面的场才开
```

命令行临时跑：`python3 run.py record <rid> --minutes 60 --audio`；常驻：`python3 run.py monitor --audio`。

需要留画面的场景只有两类：切片二创、看主播的动作和道具。纯拆话术、做话术卡，一律走 audio。

---

## 四、产物长什么样

每场一个目录，按直播间名 + 开播时间：

```
output/竞品A/20261201_200000/
├── 20261201_200000.mp4      整场成片（video 模式；audio 模式则是 .m4a）
├── chunk_000.ts             原始分块，留 14 天（keep_days 控制）
├── meta.json                场次信息
├── 逐字稿.txt               带时间戳，一行一句
├── 逐字稿.srt               可直接进剪映/PR
├── 逐字稿_分段.md           5 分钟一段，方便按段回听
├── 话术拆轮.md              给人看的：八格视图 + 环节 + 自检
├── 话术拆轮.json            给程序看的
└── raw_话术库.json          给《话术库》技能 import 的
```

拆轮不是按时间切，是按**品名**切——跟你技能里 `02-拆解.md` 的判据一致：一轮 = 同一个主推品从报品到被下一个品顶替。单品场次则在"报品 + 已有逼单"处开新轮，相当于把回环轮拆出来。

每场还给一组自检数，对照你技能里的实测基准：

- 轮数 6–10/小时、单轮 5–10 分钟
- 讲品 50–65%、逼单 15–25%、答疑 5–15%
- 偏离就单独列一行"值得看一眼"，不判错，只提示

---

## 五、进话术库

```bash
# 拷到自己 Windows 机器后
python scripts/lib.py import --file raw_话术库.json --class 健康食品 --collected 2026-12-01
```

`raw_话术库.json` 的字段是照 `extract.py` 的 `sources/segments` 结构写的（sid / seg_count / char_count / span_sec / segments[idx,t0,t1,sec,text]），入库后 `rounds.py`、`lib.py tag` 都能直接吃。

拆轮结果里的 `item / hook_type / close_type / proof / risk` 已经是八字段里的五个，`reuse` 和 `note` 留空等人工补——机器不猜这两项。

---

## 六、转写怎么选

| 模型 | 大小 | 4 核 CPU 大概速度 | 适合 |
|---|---|---|---|
| `small` | ~480MB | 约 0.3–0.5 倍实时（2 小时场约 40–70 分钟） | 默认，够抓关键词 |
| `medium` | ~1.4GB | 约 0.15–0.25 倍实时 | 话术要逐句抄，准头明显更好 |
| `large-v3` | ~3GB | 不建议纯 CPU | 有显卡再上 |

改 `config/anchors.yaml` 里的 `transcribe_model` 即可。第一次跑会下模型到 `data/models`，之后复用。

带背景音乐、多人连麦的场次准确率会掉，这是模型问题不是链路问题；对拆轮影响主要在高频词和环节边界，人工复核那几行就行。

另有个坑已经默认关掉了：给模型喂"链接/上车/库存"这类提示词能小幅提升术语识别，但**纯音乐、纯静音间会让模型照着提示词回吐假句子**（实测一条音乐样本直接吐出"词：链接、上车、库存…"）。`transcribe_prompt: false` 是默认值；确认自己的场次全程有人说话、且术语识别明显不准时，再打开它。

---

## 七、稳定性设计

- **签名地址会过期**：每 `chunk_minutes`（默认 30 分钟）重新向接口要一次地址、开新的 ffmpeg 进程续录，老进程正常收尾。长场次不会因为 token 到期整段断掉。
- **断流自动重连**：ffmpeg 带 `-reconnect` 参数；彻底断了就等下一轮轮询重新起。
- **下播判定**：连续 3 次（默认，`offline_confirm`）都不在播才收工，避免主播短暂重启被切场。
- **录完即合**：每录一块就合并一次 mp4/m4a，随时有能用的文件，不怕后面崩；合并先写 `.part` 再原子替换，不会"合到一半把正片也弄坏"。
- **崩溃续录**：进程被强杀后重新启动，30 分钟内发现"没写 meta 的场次"就续在原目录、原分块编号上，不会另起一个空场次。
- **孤儿清理**：续录前扫描命令行里带该场次路径的 ffmpeg 进程并收掉，避免上一轮的 ffmpeg 一直在后台写旧文件。
- **录完自动转写**：转写排队串行执行（4 核机器一次只跑一个模型），不抢 CPU 导致录制掉帧。

已知限制：

- 评论区、弹幕、在线人数曲线不落库，只有开播时的快照（要这些得另接大屏接口）。
- 一次只能跑一个浏览器实例（profile 目录锁），多开要复制 `profile_dir`。
- 抖音改版会动接口字段，`recorder/browser.py` 里的解析是唯一需要跟着改的地方。

---

## 八、边界

录别人的直播用于内部对标、拆话术、复盘是常规操作；**原片对外二次发布**涉及著作权和平台规则，别踩。脚本里没有做任何去水印、绕风控、伪造指纹的动作，也不该加。

---

## 九、这轮从小绿点身上补的四件事

拆了一遍小绿点的程序目录（`soft.db` 其实是个 9.79MB 的 PE，版本 4.1.3.7，真正的主程序被改名藏起来了），挑了对我们有用的四条落地：

**1. 守护进程**
`guard.py` 盯着主程序，退出/崩溃后自动拉起，重启间隔 5s 起、指数退避到 60s；跑满 10 分钟稳定后重置退避。

```bash
python3 guard.py -- app.py --no-browser     # 守护界面版
python3 guard.py -- run.py monitor          # 守护 CLI 版
```

Windows 双击 `守护启动.bat`，日志在 `logs/watchdog.log`。

**2. 崩溃续录**
判据：场次目录里没有 `meta.json`、还有 `chunk_*.ts`、最后一块的修改时间在 `resume_window`（默认 30 分钟）内。
命中就续在原目录上，分块编号接着排；续录前先按场次路径清理上一轮残留的 ffmpeg 进程。

实测（云主机 + 真实直播间）：录到 0.5MB 时 `SIGKILL` 模拟崩溃，重启后日志打出
`[resume] 续录上一场…（已有 1 块）` 和 `[clean] 清理上次残留的 ffmpeg 进程 1 个`，
最终合出 1.3 分钟 m4a，`meta.json` 里 `resumed: true`。

**3. 收工删 ts**
录制阶段始终先落 ts（流式、断流也不废片），收工 remux 成 mp4/m4a，校验时长正常后才删分块。
`keep_ts: false` 是默认；要留原片改成 true。小绿点那套"ts + 转码 mp4 双份留着"在 19GB 素材里差不多一半是冗余，不学。

**4. 飞书推送 + 手机访问**
`config/anchors.yaml` 的 `notify` 段填群机器人地址即可，开播 / 开录 / 收工各推一条，默认 `@所有人`：

```yaml
notify:
  enabled: true
  type: feishu
  webhook: "https://open.feishu.cn/open-apis/bot/v2/hook/xxxx"
  at_all: true
```

手机访问：`python3 app.py --lan`，启动时会打印 `http://<内网IP>:8899/`，同一 WiFi 下手机直接开界面启停。

另有两处照它的字段结构补齐了：直播间卡片支持 `platform / sec_uid / unique_id / avatar / disabled`（停用不删卡），设置页加了「一键开始全部 / 全部停止」。

---

## 十、目录结构与回归测试

根目录只留主程序、入口脚本和打包配置：

```
live-recorder\
├─ app.py / desktop.py / run.py / guard.py / check_words.py / live_guard.py / script_guard.py
├─ gui\              manager.py（任务与状态）、server.py（页面 + JSON API）
├─ recorder\         录制内核：platforms / browser / ffrec / session / transcribe / proofread / split / naming / notify
├─ tests\            自动化回归测试（unittest，不联网、不碰真实数据）
├─ dev\              历史验证脚本、截图、旧日志、参考资料（见 dev\README.md，不随安装包分发）
├─ config\ bin\ data\ output\ logs\   配置、ffmpeg、模型与浏览器数据、开发态录制输出、运行日志
├─ build\            打包配置（recorder.spec / recorder_lite.spec / setup.iss / setup_lite.iss / make_icon.py）
├─ dist\ 安装包\       PyInstaller 产物与 Inno Setup 安装包
└─ run_tests.py  回归测试.bat
```

回归测试：

```powershell
.venv\Scripts\python.exe run_tests.py        # 或双击 回归测试.bat；全部约 20 秒
.venv\Scripts\python.exe run_tests.py words  # 只跑名字带 words 的用例
```

覆盖范围：

| 文件 | 测什么 |
|---|---|
| `tests/test_words.py` | 违禁词四层匹配、词库自带用例、白名单不误报、60 秒冷却去重、srt 解析与输出 |
| `tests/test_script_guard.py` | 话术解析成轮次/卖点/别名、卖点匹配打分、轮次开始-送转写-结算全流程、报告摘要不带大字段、详情接口取全文 |
| `tests/test_recorder_core.py` | 命名模板、链接解析、平台识别与快手/小红书房间解析、盯盘时段（含跨零点）、精转本地把关（置信度/长度/改字比例）、推送渲染与告警载荷、配置加载、话术成稿生成 |
| `tests/test_manager_and_api.py` | 场次列表与派生缓存、`/api/state`、盯播接口已全部 404、POST 来源校验（CSRF 闸门）、文件接口越权拦截、前端调用接口与后端路由一致性 |
| `tests/test_ui_smoke.py` | 页面 JS 语法（node --check）、关键元素齐全、已删页签不再出现；真浏览器打开三个页签无报错、设置页输入不被轮询覆盖 |

改了代码、重新打包前跑一遍；新增接口或改动前端路径后，`test_js_endpoints_all_routed` 会自动提醒是否有漏挂路由。

---

## 十一、版本号与长稳监控

版本号只在 `recorder/__init__.py` 的 `APP_VERSION` 定义一处，`/api/state` 的 `meta.version` 带出去，界面标题旁、设置页底部「版本」和窗口标题都读它。`build/setup.iss`（标准版）、`build/setup_lite.iss`（简易版）里的 `AppVersion` 与 `使用说明.txt` 的安装包文件名由 `tests/test_version.py` 校验一致，改版本时三处一起改（`打包成exe.bat` 会自动从代码里取版本号拼输出文件名并连编两个安装包）。

长稳监控（对运行中的实例做定时采样）：

```powershell
.venv\Scripts\python.exe soak_test.py --minutes 120 --interval 30   # 或双击 稳定性测试.bat
.venv\Scripts\python.exe soak_test.py --minutes 480                   # 跑 8 小时
```

每次采样记录：`/api/state` 轮询接口的耗时与大小、程序进程树（主进程 + ffmpeg / 浏览器 / node）的内存合计与 CPU、磁盘剩余、场次占用、日志体积。结束（或 Ctrl+C）输出总结并按三项判 PASS / WARN：接口是否失败或 >2 秒、内存首尾趋势（首四分之一与末四分之一中位数）、整体是否异常。逐次明细与总结写到 `dev/soak/soak_<时间>.csv/.txt`。
