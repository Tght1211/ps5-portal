<div align="center">

# 🎮 PS5 Portal

**专为 Console Remote & PXPlay（原 PSPlay）打造的异地公网 IPv6 直连 PS5 远程游玩网关与管理台**

*Skill + Web 一体化 · 零公网 IPv4 依赖 · 自动跟随 IPv6 与 PS5 · 内置 `ddns-go` 动态域名 & 跨平台串流网络医生*

[![Platform](https://img.shields.io/badge/macOS-Home%20Host-0071e3?style=flat-square&logo=apple&logoColor=white)](#快速上手)
[![Clients](https://img.shields.io/badge/Clients-Console%20Remote%20%7C%20PXPlay%20%7C%20Chiaki--ng-16a34a?style=flat-square)](#客户端连接配置console-remote--pxplay--chiaki-ng)
[![IPv6](https://img.shields.io/badge/Network-IPv6%20Direct%20Relay-5e5ce6?style=flat-square)](#系统架构)
[![DDNS](https://img.shields.io/badge/DDNS-ddns--go%20Integrated-0891b2?style=flat-square)](#可选内置-ddns-go-动态域名)
[![License](https://img.shields.io/badge/License-MIT-64748b?style=flat-square)](LICENSE)

<br/>

<img src="docs/screenshots/overview-light.png" alt="PS5 Portal 概览页（Apple 浅色主题）" width="920"/>

</div>

---

## ✨ 为什么做这个项目？

在国内家宽普遍没有公网 IPv4、但**几乎 100% 原生分配公网 IPv6** 的环境下，用 **Console Remote**、**PXPlay（原 PSPlay）** 或 **Chiaki-ng** 异地低延迟直连家里 PS5，长期面临 4 个核心痛点：

| 痛点 | PS5 Portal 的解决方案 |
| --- | --- |
| **PS5 本身不支持公网 IPv6 远程直连**（PS5 Remote Play 仅走 IPv4） | 家里常开 Mac 运行轻量 `sing-box` 内核，将本机公网 IPv6 端口（TCP `9295` + UDP `9295–9297, 9302`）无损低延迟转发到局域网 PS5 IPv4。 |
| **运营商重拨换 IPv6 / PS5 换内网 IP 导致失联** | 后台 60 秒自动跟踪本机公网 IPv6 变更并热重载；30 秒自动发现并校验 PS5 Device ID（同时兼容主网与 macOS 互联网共享网桥）；内置 **`ddns-go`** 自动同步固定 `AAAA` 子域名。 |
| **外网裸奔不安全，又不想折腾复杂防火墙命令** | 网页端一键切换 **开放模式 / 公网 IPv6 白名单模式**，支持设备备注管理、实时连接事件审计与 `scrypt` 登录鉴权。 |
| **异地串流卡顿、掉帧，分不清问题在哪一段** | 内置跨平台 **Stream Doctor（IPv6 串流网络医生）**，支持网页端一键并发体检（PS5 内网、网关、Wi-Fi 信道、公网 IPv6）、家宽直连测速生成安全码率建议，以及 60fps UDP 双端压测归因。 |

---

## 🖼 界面预览

### 浅色纯净（Apple Pure Light）与 钛灰深色（Titanium Dark）一键切换

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/overview-light.png" alt="概览页 - 浅色模式"/>
      <p align="center"><b>概览页（浅色默认）</b> · 固定域名一键复制、PS5 真机状态与实时光流链路拓扑</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/overview-dark.png" alt="概览页 - 钛灰深色模式"/>
      <p align="center"><b>概览页（Titanium Dark）</b> · 柔和钛灰分层与电光绿串流实时呼吸态</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/network-doctor.png" alt="网络体检与宽带测速"/>
      <p align="center"><b>网络体检（Stream Doctor）</b> · 四维延迟健康进度条、家宽上行实测与实时转发事件</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/settings.png" alt="设置页 - 访问权限与动态域名"/>
      <p align="center"><b>控制中心设置页</b> · 通栏 IPv6 白名单、`ddns-go` 动态域名、PS5 绑定与码率仪表盘</p>
    </td>
  </tr>
</table>

---

## 🧭 系统架构

```mermaid
flowchart LR
  subgraph Remote["异地串流客户端（5G/4G 或 IPv6 Wi-Fi）"]
    CR["Console Remote / PXPlay / Chiaki-ng"]
  end

  subgraph DNS["可选动态域名（ddns-go）"]
    DDNS["固定子域名 AAAA<br/>例：ps5-home.example.com"]
  end

  subgraph HomeMac["家里常开 Mac（PS5 Portal 主机）"]
    SB["sing-box IPv6 转发<br/>TCP 9295 · UDP 9295-9297, 9302"]
    WATCH["后台守护 LaunchAgents<br/>IPv6 跟随 · PS5 发现 · 流量与健康"]
    WEB["Web 控制台 (127.0.0.1:8785)<br/>Apple 双主题 · 体检 · 连接指南"]
    SKILL["AI Agent Skill<br/>ps5_ctl.py + stream_doctor.py"]
  end

  subgraph LAN["家里局域网 / Mac 互联网共享网桥"]
    PS5["PlayStation 5<br/>局域网 IPv4 (有线 / 5GHz)"]
  end

  CR -- "解析固定域名" --> DDNS
  CR -- "公网 IPv6 直连低延迟串流" --> SB
  SB -- "透明转发到内网 IPv4" --> PS5
  WATCH -. "热重载 / 实时同步" .-> SB
  WATCH -. "直读监听 IPv6（免疫代理）" .-> DDNS
  WEB <--> WATCH
  SKILL <--> WATCH
```

---

## 🚀 核心特性

- **🎯 专为 Console Remote / PXPlay / Chiaki-ng 优化**
  - 内置网页右上角 **`? 连接与配置指南`** 弹窗，自动嵌入你当前生效的动态域名 / 公网 IPv6 与推荐码率，一步步指引首次局域网 PIN 配对与异地手动直连。
- **🌐 可选内置 `ddns-go` 动态域名**
  - 支持火山引擎 TrafficRoute、阿里云、腾讯云、DNSPod、Cloudflare、华为云等 13 家主流 DNS 服务商；
  - `ddns-go` 以 `-noweb` 轻量常驻运行，**直接读取 `sing-box` 实际监听的公网 IPv6**（彻底免疫 Clash / 透明代理与 macOS 临时隐私 IPv6 干扰），并绕过本机代理实时核验公网 `AAAA` 解析。
- **🤖 PS5 多网段自动发现与防自反射**
  - 支持同时扫描主局域网与 macOS 互联网共享网桥（`bridge100`），自动排除本机 Mac 网卡避免 `sing-box` 端口自反射假设备，30 秒周期核对 12 位 PS5 `Host-ID`。
- **📊 智能游玩记录与码率顾问**
  - 自动将短时重连（间隔 `<= 15 分钟`）合并为清晰游玩场次，支持 24 小时时间轴、日/周/月/年多维度流量统计，以及基于家里实测上行带宽的渐变半圆弧安全码率建议。
- **🩺 跨平台 Stream Doctor 串流网络医生**
  - 集成 `ipv6-stream-doctor` 零依赖诊断引擎（macOS + Windows），支持一键体检家里 Wi-Fi 信道、网关第一跳、PS5 内网抖动与公网 IPv6 基准，并支持 60fps UDP 视频流仿真压测与 Bufferbloat 归因。
- **🔌 Skill + Web 一体化**
  - 既可通过 Web 面板（支持桌面与移动端悬浮底栏）可视化操作，也可通过 `skills/ps5-portal/` 接入 AI Agent，一句话查状态、切白名单、扫 PS5、触发测速与远程排障。

---

## ⚡ 快速上手

> 第一次接触公网 IPv6 / 光猫改桥接的新手，建议同步阅读保姆级全流程文档：👉 **[docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)**

### 第 1 步：开箱自检（检测 Mac 公网 IPv6、光猫桥接与局域网 PS5）

```bash
git clone https://github.com/Tght1211/ps5-portal.git
cd ps5-portal
python3 scripts/preflight-check.py
```

自检脚本会自动检测：
- 本机是否已获得运营商公网 IPv6（`240e:` / `2409:` / `2408:` 等）以及直连外网 `ping6` 延迟；
- 网关路由层级是否存在双层 NAT（提示是否需要将光猫改为桥接、关闭主路由器 IPv6 防火墙）；
- 局域网内在线或联网待机的 PS5 主机。

### 第 2 步：从零一键初始化并启动（macOS 家里端主机）

```bash
# 一键安装 Python 环境、官方 sing-box、ddns-go，生成初始配置并启动全部 LaunchAgents
bash scripts/bootstrap-macos.sh --with-ddns

# 可选：软链安装统一 AI Agent Skill 到 ~/.agents / ~/.claude / ~/.codex
bash scripts/install-skills.sh
```

> 脚本为**幂等安全设计**，不会覆盖已有的网页账号、转发配置、DDNS 密钥或 SQLite 历史数据。日常拉取更新后可直接运行 `bash scripts/deploy-local.sh` 同步并热重启服务。

启动完成后，浏览器打开 **http://127.0.0.1:8785/** （初始凭据保存在 `~/Library/Application Support/local.console-remote.ps5-portal/initial-credentials.txt`，登录后请立即在设置页改密）。

### 第 3 步：PS5 主机端开启 3 个开关

1. `设定` → `系统` → `远程游玩` → 打开 **启用远程游玩**；
2. `设定` → `系统` → `省电` → `设定待机模式中可用的功能` → 打开 **保持与互联网的连接** 与 **启用通过网络打开 PS5 电源**；
3. 日常不玩时选择 **进入待机模式（橙灯）**，异地客户端即可随时远程唤醒开机。

---

## 📱 客户端连接配置（Console Remote / PXPlay / Chiaki-ng）

> **首次配对提醒**：无论使用 Console Remote、PXPlay 还是 Chiaki-ng，首次注册 PS5（输入 PS5「关联设备」8 位配对码）都需要与 PS5 在同一局域网完成；配对一次后，以后异地直连**无需重新配对**。

| 客户端 | 适用平台 | 异地直连地址填法 | 推荐画质与参数 |
| --- | --- | --- | --- |
| **Console Remote** | iOS / iPadOS / macOS | 打开手动远程连接 / 自定义主机，直接粘贴 `ps5-portal` 概览页复制的 **固定动态域名**（推荐）或 **公网 IPv6**（无需端口与协议头） | `1080p` · `60 FPS` · `HEVC (H.265)` · 手动码率对齐面板建议值 |
| **PXPlay（原 PSPlay）** | iOS / Android / Mac / Windows / Linux | 进入 **Remote Connect → Manual Remote Connection**，粘贴固定域名或公网 IPv6 即可自动唤醒并直连 | `1080p` · `60 FPS` · 开启 `HEVC` · 码率设为手动（如 `15,000–20,000 kbps`） |
| **Chiaki-ng** | Steam Deck / Windows / macOS / Linux | 点右上角 **`+` (Add Manual Host)**，**Host** 填固定域名或公网 IPv6，选择已注册主机 | `1080p` · `60 FPS` · `H265` · 开启平台硬解（VideoToolbox / VAAPI / D3D11VA） |

> 💡 **异地网络提示**：手机 5G/4G 流量几乎 100% 原生支持公网 IPv6，外出最省心；如果酒店/公司 Wi-Fi 只有纯 IPv4 导致超时，切手机热点即可秒连。

---

## 🎛 可选：内置 `ddns-go` 动态域名

1. 确保已通过 `--with-ddns` 或 `bash scripts/install-ddns-go.sh` 安装组件；
2. 在你的 DNS 服务商（火山引擎 TrafficRoute / 阿里云 / 腾讯云 / DNSPod / Cloudflare 等）创建一个**仅带 DNS 解析权限的最小权限子用户密钥**；
3. 进入网页 **「设置 → 动态域名（DDNS）」**，选择服务商、填入专用于家宽 IPv6 的子域名与凭据，点 **「保存并应用」**；
4. 同步成功后，**概览页**会自动将固定域名升格为主连接地址，以后电信/联通/移动重拨换 IPv6 前缀均在 2 分钟内全自动更新。

---

## 🤖 AI Agent Skill 与常用 CLI

项目内置零第三方依赖的统一管理 CLI [ps5_ctl.py](skills/ps5-portal/scripts/ps5_ctl.py) 与跨平台网络医生 [stream_doctor.py](skills/ps5-portal/scripts/stream_doctor.py)：

```bash
# 1. 开箱 IPv6 与环境自检
python3 skills/ps5-portal/scripts/ps5_ctl.py preflight

# 2. 查看转发、公网 IPv6、PS5 目标、白名单、DDNS、测速与日志全量状态
python3 skills/ps5-portal/scripts/ps5_ctl.py status

# 3. 访问权限与 DDNS 快捷控制
python3 skills/ps5-portal/scripts/ps5_ctl.py access mode open          # 开放模式
python3 skills/ps5-portal/scripts/ps5_ctl.py access mode restricted    # 白名单模式
python3 skills/ps5-portal/scripts/ps5_ctl.py ddns status               # 查看 DDNS 与公网 AAAA 对账
python3 skills/ps5-portal/scripts/ps5_ctl.py ddns sync                 # 立即触发同步

# 4. 跨平台串流网络体检与 60fps UDP 压测探针
python3 skills/ps5-portal/scripts/stream_doctor.py local --scan-lan --check-uplink
python3 skills/ps5-portal/scripts/stream_doctor.py diagnose --target <PS5_IPv4>
python3 skills/ps5-portal/scripts/stream_doctor.py server --port 9309 --duration 600
```

---

## 🗂 目录结构

```text
ps5-portal/
├── docs/
│   ├── SETUP_GUIDE.md            # 从零上手保姆级指南（光猫桥接、PS5设置、客户端填法与排障）
│   └── screenshots/              # 脱敏 Web 控制台预览截图
├── portal/                       # Flask Web 后端 + Apple 浅/深双主题响应式前端 SPA
│   ├── portal.py
│   ├── requirements.txt
│   └── static/                   # index.html, app.css, app.js, ps5-hero.webp
├── relay/                        # macOS sing-box 转发、IPv6/PS5 自动跟随、ddns-go 管理与健康监测
├── skills/
│   └── ps5-portal/               # 统一 AI Agent Skill（日常运维 + ipv6-stream-doctor）
│       ├── SKILL.md
│       ├── references/platform-tuning-guide.md
│       └── scripts/{ps5_ctl.py,stream_doctor.py}
└── scripts/
    ├── preflight-check.py        # 开箱自检：公网 IPv6、外网直连、双层 NAT 检测与 PS5 发现
    ├── bootstrap-macos.sh        # macOS 从零一键初始化与启动全部 LaunchAgents
    ├── install-ddns-go.sh        # 可选：安装官方最新版 ddns-go
    ├── install-skills.sh         # 软链安装 Skill 到本地 AI Agent 目录
    └── deploy-local.sh           # 同步代码到本地运行目录并重启服务（完整保留个人数据）
```

---

## 🔒 安全与隐私隔离

- **代码与个人数据物理隔离**：本仓库仅保存纯净源码与文档；所有登录账号、密码哈希（`scrypt`）、公网 IPv6、PS5 Host-ID、白名单设备、DNS API 密钥、SQLite 历史账本与运行日志全部保存在本机 `~/Library/Application Support/local.console-remote.ps5-*`（权限 `0600` / `0700`），绝不进入 Git。
- **安全 Web 默认策略**：本机面板默认仅监听 `127.0.0.1:8785`（如需公网访问建议通过 `frpc` 或 Cloudflare Tunnel 反代 HTTPS），内置 `HttpOnly + SameSite=Strict` 会话、CSRF 令牌校验、Origin 核验与严格 CSP（零外链脚本与字体）。
- **凭据不回传明文**：DDNS 接口永不向前端返回已保存的明文 Secret，修改其他参数时留空即可保留原密钥。

---

## 📄 License

[MIT License](LICENSE)
