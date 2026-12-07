# PS5 Portal · Skill + Web 一体化远程串流管理与诊断平台

面向 **PS5 Remote Play（公网 IPv6 直连 / 家中 Mac 转发）** 的轻量级 **Skill + Web** 管理平台，整合了 **Web 控制台**、**macOS `sing-box` IPv6 转发守护脚本** 与 **跨平台 `ipv6-stream-doctor` 串流网络医生**，全面替代笨重的本地桌面 App。

---

## 核心特性

- **Web 控制台（`portal/`）**：
  - **Apple 风格双主题与移动适配**：默认纯净浅色（Apple Pure Light），支持一键切换质感钛灰深色（Titanium Dark），移动端自动切换悬浮磨砂底栏。
  - **实时总览与智能游玩记录**：当前公网 IPv6 与可选动态域名一键复制、前缀变更提醒、PS5 在线与可达性、碎片重连自动合并的今日游玩时段与胶囊柱状图。
  - **串流网络体检（内置 Stream Doctor）**：在网页端一键并发实测家里 Wi-Fi 信号/信道、网关第一跳、公网 IPv6 基准与 PS5 内网延迟/丢包，并附带实时健康进度条。
  - **宽带与线路测速**：动态识别当前默认出口网卡（兼容 `en0` 有线与 `en1` Wi-Fi 共享），支持国内直连测速、Cloudflare 采样与浏览器端测速，并自动生成串流码率建议。
  - **主机管理**：同时扫描主局域网与 macOS 互联网共享网桥（自动屏蔽本机 Mac 网卡避免 `sing-box` 自反射），支持 PS5 设备 ID 校验与 30 秒自动跟随切换。
  - **公网 IPv6 访问控制**：支持「开放模式」与「IPv6 白名单模式」一键切换及设备增删，并支持最近 60 条转发事件日志查看与网页账号安全改密。
  - **可选高级功能 · 动态域名（DDNS，内置 `ddns-go` 集成）**：支持火山引擎 TrafficRoute、阿里云、腾讯云、DNSPod、Cloudflare、华为云等 13 家服务商；直接读取 `sing-box` 实际监听公网 IPv6（免疫透明代理干扰），并在网页内实时校验公网 `AAAA` 解析。
- **统一 Agent Skill（`skills/ps5-portal/`）**：
  - `ps5_ctl.py`：零第三方依赖 CLI，支持 AI Agent 一句话查询全量状态、切白名单、扫 PS5、触发测速、瘦身日志、重启 Web 服务。
  - `stream_doctor.py`：跨平台（macOS + Windows）零依赖网络诊断与 60fps UDP 满载压测引擎，支持单端体检、双端二分法归因、iPad/iPhone AWDL 抖动定位与一键打包同步。
- **代码与个人状态彻底分离**：
  - 本仓库只存纯净源码与 Skill，不含任何账号密码、公网 IPv6、主机 ID、SQLite 数据库或运行日志；所有个人运行时状态均保存在本机 `~/Library/Application Support/local.console-remote.ps5-*`。

---

## 目录结构

```text
ps5-portal/
├── docs/
│   └── SETUP_GUIDE.md            # 从零上手保姆级指南（IPv6/光猫桥接、PS5设置、PXPlay/Chiaki-ng 填法）
├── portal/                       # Flask Web 后端 + Apple 浅/深色双主题响应式前端 SPA（内置连接指南弹窗）
│   ├── portal.py
│   ├── requirements.txt
│   └── static/
├── relay/                        # macOS sing-box 转发管理、IPv6 跟随、ddns-go 管理、健康监测与日志自动瘦身
├── skills/
│   └── ps5-portal/               # 统一 AI Agent Skill（管理 + ipv6-stream-doctor）
│       ├── SKILL.md
│       ├── references/platform-tuning-guide.md
│       └── scripts/{ps5_ctl.py,stream_doctor.py}
└── scripts/
    ├── preflight-check.py        # 开箱自检：Mac 公网 IPv6、外网直连、光猫双层 NAT 检测与 PS5 发现
    ├── bootstrap-macos.sh        # 零基础一键初始化安装与启动全部 macOS LaunchAgents
    ├── install-skills.sh         # 软链安装 Skill 到 ~/.agents / ~/.claude / ~/.codex
    ├── install-ddns-go.sh        # 可选：安装官方最新版 ddns-go 到本地运行目录
    └── deploy-local.sh           # 同步代码到本地运行目录并重启 ps5-portal（保留个人数据）
```

---

## 快速上手（新手推荐先读 [完整配置指南](docs/SETUP_GUIDE.md)）

### 1. 开箱自检（检测 Mac 公网 IPv6、光猫桥接与局域网 PS5）
```bash
python3 scripts/preflight-check.py
```

### 2. 从零一键初始化并启动（已部署用户可直接用 `deploy-local.sh` 更新）
```bash
# 一键安装 sing-box + ddns-go + Python 环境 + 初始化账号与后台 LaunchAgents
bash scripts/bootstrap-macos.sh --with-ddns

# 安装 Agent Skill（软链模式）
bash scripts/install-skills.sh
```
启动后访问 `http://127.0.0.1:8785/`，点击右上角 **「? 连接指南」** 可直接查看 PS5 设置、PXPlay / Chiaki-ng 逐项填法并一键复制当前连接地址。

### 3. 日常更新部署到本地（保留个人账号与历史数据）
```bash
bash scripts/deploy-local.sh
```

### 4. 常用 CLI 示例
```bash
# 查看 PS5 转发、公网 IPv6、白名单、DDNS、测速与日志全量状态
python3 skills/ps5-portal/scripts/ps5_ctl.py status

# 查看或立即触发 ddns-go 动态域名同步
python3 skills/ps5-portal/scripts/ps5_ctl.py ddns status
python3 skills/ps5-portal/scripts/ps5_ctl.py ddns sync

# 一键体检家里网络与 PS5 内网延迟
python3 skills/ps5-portal/scripts/stream_doctor.py local --scan-lan --check-uplink
python3 skills/ps5-portal/scripts/stream_doctor.py diagnose --target <PS5_IPv4>

# 启动 60fps UDP 串流压测探针服务端（供异地电脑跨网压测）
python3 skills/ps5-portal/scripts/stream_doctor.py server --port 9309 --duration 600
```
