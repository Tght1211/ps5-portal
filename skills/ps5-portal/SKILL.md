---
name: ps5-portal
description: >-
  PS5 Remote Play 统一管理与跨平台 IPv6 串流网络医生技能（Skill + Web 一体化）。
  覆盖家里端 PS5 IPv6 转发控制（公网 IPv6 状态、PS5 自动发现与切换、开放/白名单权限管理、实时连接事件日志、动态出口宽带测速、日志自动瘦身、Web 控制台运维）以及跨平台（macOS + Windows）Wi-Fi 信道扫描、分段链路归因、60fps UDP 串流与 Bufferbloat 压测。
  当用户提到 PS5 远程游玩管理、PS5 网页控制台、IPv6 白名单或开放模式、PS5 内网连接/卡顿排障、宽带上行实测、启动或连接串流测速探针、检测 Wi-Fi 质量与推荐信道时触发。
---

# PS5 Portal & IPv6 Stream Doctor（Skill + Web 一体化）

本技能整合了 **PS5 IPv6 转发与 Web 面板控制引擎** [ps5_ctl.py](./scripts/ps5_ctl.py) 与 **跨平台零依赖网络诊断引擎** [stream_doctor.py](./scripts/stream_doctor.py)，替代传统笨重的本地桌面 App，采用 **「轻量化常驻守护进程 + Web 面板 + Agent Skill」** 架构。

## Python 运行约定

- **macOS / Linux**：`python3 "<SKILL_DIR>/scripts/ps5_ctl.py" <子命令>` 或 `python3 "<SKILL_DIR>/scripts/stream_doctor.py" <子命令>`
- **Windows（异地串流客户端）**：`python "<SKILL_DIR>\scripts\stream_doctor.py" <子命令>`（若无 `python` 则用 `py -3`）。
- 诊断命令追加 `--json` 可输出结构化结果便于精准分析。

---

## 模块一：PS5 转发与 Web 面板日常管理（家里端 Mac）

所有管理操作均通过 [ps5_ctl.py](./scripts/ps5_ctl.py) 读写本地运行时目录（默认 `~/Library/Application Support/local.console-remote.ps5-ipv6` 与 `ps5-portal`，可通过 `PS5_RELAY_DIR` / `PS5_PORTAL_DIR` 覆盖）：

0. **新手从零开箱自检（检测 Mac 公网 IPv6、光猫桥接/双层 NAT 痕迹、局域网 PS5 与组件状态）**
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" preflight
   ```
   - 完整的从零部署（光猫桥接、一键安装 `scripts/bootstrap-macos.sh`、PS5 设置、PXPlay / Chiaki-ng 填写方法）见仓库文档 `docs/SETUP_GUIDE.md`。
1. **一键查看全量状态（转发、公网 IPv6、PS5 目标、白名单、最新测速、日志体积、Web 存活）**
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" status
   ```
2. **PS5 主机发现与自动跟随（同时支持主网段与 macOS 互联网共享网段）**
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" console status
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" console discover
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" console mode auto
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" console apply --ip <PS5_IPv4> --host-id <12位HostID>
   ```
3. **公网 IPv6 访问模式（开放 vs 白名单）与设备增删**
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" access list
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" access mode open          # 开放模式（::/0）
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" access mode restricted    # 白名单模式
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" access add --name "朋友的 iPad" --ipv6 "<2xxx:...>"
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" access remove --ipv6 "<2xxx:...>"
   ```
4. **查看近期转发事件、触发直连宽带测速、刷新公网 IPv6 与日志瘦身**
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" events --limit 30
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" speed
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" refresh-ipv6
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" trim-logs
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" service status
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" service restart-portal
   ```
5. **动态域名 DDNS（可选高级功能，集成 `ddns-go`）**
   - 在 Web 面板「设置 → 高级功能 · 动态域名（DDNS）」配置子域名与 DNS 服务商凭据（支持火山引擎 TrafficRoute、阿里云、腾讯云、DNSPod、Cloudflare、华为云等），`ddns-go` 以 `-noweb` 后台守护运行并直接读取 `sing-box` 当前监听公网 IPv6（免疫透明代理干扰），密钥仅存放于本机 `0600` 运行时目录。
   ```bash
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" ddns status
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" ddns sync
   python3 "<SKILL_DIR>/scripts/ps5_ctl.py" ddns stop
   ```

---

## 模块二：IPv6 串流网络体检与双端协同排障（Stream Doctor）

既可在 Web 面板「网络 → 串流网络体检」一键触发，也可通过 `ps5_ctl.py doctor ...` 或直接运行 `stream_doctor.py` 执行更深度的跨网排障：

### 场景 A：当前在【家里端 Mac】
1. **全面体检家里 Wi-Fi、网关、公网 IPv6、宽带上行与局域网 PS5**
   ```bash
   python3 "<SKILL_DIR>/scripts/stream_doctor.py" local --scan-lan --check-uplink --json
   ```
   - ⚠️ 若本机开启了系统 HTTP/SOCKS 代理，`networkQuality` 可能绑定 `lo0` 走代理导致延迟偏高；此时优先结合 `ps5_ctl.py speed`（内置 `speedtest-go` 绕代理直连国内节点）或直连压测交叉验证。
   - 已知 PS5 内网 IP（如 `192.168.1.50`）时，直接跑高密度并发对比：
     ```bash
     python3 "<SKILL_DIR>/scripts/stream_doctor.py" diagnose --target <PS5内网IP> --json
     ```
2. **启动 60fps UDP 串流探针服务端（供异地电脑跨网满载压测）**
   ```bash
   python3 "<SKILL_DIR>/scripts/stream_doctor.py" server --port 9309 --duration 600
   ```
   - 将控制台输出的完整 `stream-test` 命令（含公网 IPv6 与随机 `--token`）直接展示给用户。

### 场景 B：当前在【异地端 Windows / Mac】
1. **体检异地本地 Wi-Fi、信道拥挤度与第一跳网关毛刺**
   ```bash
   python "<SKILL_DIR>/scripts/stream_doctor.py" local
   ```
2. **黄金二分法分段归因（同时对比 PS5 与家里 Mac 公网 IPv6）**
   ```bash
   python "<SKILL_DIR>/scripts/stream_doctor.py" diagnose --target <家里PS5_IPv6> --home-peer <家里Mac_IPv6>
   ```
   - 异地终端是 iPad / iPhone 时，可附加 `--client-device <异地iPad局域网IP>` 抓现行 AWDL 100ms 切信道毛刺。
3. **真实 60fps UDP 视频流 + Bufferbloat + Path MTU 满载压测**
   ```bash
   python "<SKILL_DIR>/scripts/stream_doctor.py" stream-test --target <家里Mac_IPv6> --port 9309 --token <口令> --mbps 20
   ```
4. **一键打包跨平台诊断技能同步到另一台电脑**
   ```bash
   python3 "<SKILL_DIR>/scripts/stream_doctor.py" pack --out ~/Desktop/ipv6-stream-doctor.zip
   ```

---

## 调优与排障知识库

定位具体瓶颈后，读取 [platform-tuning-guide.md](./references/platform-tuning-guide.md) 获取针对 **PS5 有线/5GHz 强制锁频、Mac 互联网共享直连 PS5（配合透明网关）、Windows 无线网卡防漫游、macOS/iPad AWDL 149 信道优化、家宽上行 Bufferbloat 与双层 IPv6 桥接升级** 的完整落地步骤。所有涉及修改系统或路由器配置的操作，务必先说明原因并取得用户确认。
