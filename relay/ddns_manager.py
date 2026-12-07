#!/usr/bin/env python3
"""Optional ddns-go integration for keeping a fixed AAAA domain pointed at
the active sing-box IPv6 address. All credentials stay in local runtime state
outside the repository (mode 0600)."""
import contextlib
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

SUPPORT = Path.home() / "Library" / "Application Support"
PORTAL_DIR = SUPPORT / "local.console-remote.ps5-portal"
RELAY_DIR = SUPPORT / "local.console-remote.ps5-ipv6"
LABEL = "local.console-remote.ps5-ddns"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"

PROVIDERS = [
    {"id": "trafficroute", "name": "火山引擎 TrafficRoute DNS", "idLabel": "AccessKey ID", "secretLabel": "Secret Access Key", "idRequired": True, "extLabel": ""},
    {"id": "alidns", "name": "阿里云 DNS", "idLabel": "AccessKey ID", "secretLabel": "AccessKey Secret", "idRequired": True, "extLabel": ""},
    {"id": "tencentcloud", "name": "腾讯云 DNS", "idLabel": "SecretId", "secretLabel": "SecretKey", "idRequired": True, "extLabel": ""},
    {"id": "dnspod", "name": "DNSPod", "idLabel": "ID", "secretLabel": "Token", "idRequired": True, "extLabel": ""},
    {"id": "cloudflare", "name": "Cloudflare", "idLabel": "留空即可", "secretLabel": "API Token", "idRequired": False, "extLabel": ""},
    {"id": "huaweicloud", "name": "华为云 DNS", "idLabel": "Access Key ID", "secretLabel": "Secret Access Key", "idRequired": True, "extLabel": ""},
    {"id": "baiducloud", "name": "百度智能云", "idLabel": "AccessKey", "secretLabel": "SecretKey", "idRequired": True, "extLabel": ""},
    {"id": "edgeone", "name": "腾讯云 EdgeOne", "idLabel": "SecretId", "secretLabel": "SecretKey", "idRequired": True, "extLabel": ""},
    {"id": "porkbun", "name": "Porkbun", "idLabel": "API Key", "secretLabel": "Secret API Key", "idRequired": True, "extLabel": ""},
    {"id": "namesilo", "name": "NameSilo", "idLabel": "留空即可", "secretLabel": "API Key", "idRequired": False, "extLabel": ""},
    {"id": "dynv6", "name": "Dynv6", "idLabel": "留空即可", "secretLabel": "HTTP Token", "idRequired": False, "extLabel": ""},
    {"id": "vercel", "name": "Vercel", "idLabel": "留空即可", "secretLabel": "Bearer Token", "idRequired": False, "extLabel": "Team ID（可选）"},
    {"id": "godaddy", "name": "GoDaddy", "idLabel": "API Key", "secretLabel": "API Secret", "idRequired": True, "extLabel": ""},
]
PROVIDER_MAP = {p["id"]: p for p in PROVIDERS}

DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
MAX_LOG_BYTES = 512 * 1024


class Problem(Exception):
    pass


def _atomic_write(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


@contextlib.contextmanager
def _locked(relay_dir):
    relay_dir = Path(relay_dir)
    relay_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(relay_dir / "ddns.write.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def find_binary():
    candidates = [
        PORTAL_DIR / "bin" / "ddns-go",
        Path("/opt/homebrew/bin/ddns-go"),
        Path("/usr/local/bin/ddns-go"),
    ]
    which = shutil.which("ddns-go")
    if which:
        candidates.append(Path(which))
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def binary_version(binary):
    if not binary:
        return None
    try:
        res = subprocess.run([str(binary), "-v"], capture_output=True, text=True, timeout=3)
        out = (res.stdout or res.stderr or "").strip().splitlines()
        return out[0].strip() if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def active_ipv6(relay_dir=RELAY_DIR):
    """Return the exact global IPv6 address sing-box currently binds to,
    falling back to ipv6_interface.active_ipv6_interface()."""
    relay_dir = Path(relay_dir)
    profile_path = relay_dir / "direct.json"
    if profile_path.exists():
        try:
            profile = json.loads(profile_path.read_bytes())
            for inbound in profile.get("inbounds", []):
                listen = str(inbound.get("listen", "")).strip()
                if not listen:
                    continue
                try:
                    ip = ipaddress.IPv6Address(listen)
                except ValueError:
                    continue
                if ip.is_global and ip in ipaddress.IPv6Network("2000::/3"):
                    return str(ip)
        except (OSError, ValueError, TypeError):
            pass
    helper_dir = relay_dir if (relay_dir / "ipv6_interface.py").exists() else Path(__file__).resolve().parent
    if str(helper_dir) not in sys.path:
        sys.path.insert(0, str(helper_dir))
    try:
        import ipv6_interface
        _, text = ipv6_interface.active_ipv6_interface()
        for addr in ipv6_interface._addresses(text):
            return addr
    except Exception:
        pass
    return ""


def resolve_aaaa(domain):
    """Resolve live public AAAA records directly via public recursive DNS
    so local transparent proxy Fake-IP never skews verification."""
    domain = (domain or "").strip().rstrip(".")
    if not domain or not DOMAIN_RE.fullmatch(domain):
        return []
    dig = shutil.which("dig") or ("/usr/bin/dig" if os.path.exists("/usr/bin/dig") else None)
    if not dig:
        return []
    for resolver in ("223.5.5.5", "119.29.29.29", "1.1.1.1"):
        try:
            res = subprocess.run(
                [dig, "+short", "+time=2", "+tries=1", f"@{resolver}", "AAAA", domain],
                capture_output=True, text=True, timeout=4,
            )
            if res.returncode != 0:
                continue
            found = []
            for line in res.stdout.splitlines():
                token = line.strip()
                if not token or token.startswith(";"):
                    continue
                try:
                    ip = ipaddress.IPv6Address(token)
                    if ip.is_global:
                        norm = str(ip)
                        if norm not in found:
                            found.append(norm)
                except ValueError:
                    continue
            if found:
                return found
            # Empty answer from a healthy resolver means no AAAA record exists yet.
            if res.stdout.strip() == "":
                return []
        except (OSError, subprocess.SubprocessError):
            continue
    return []


def default_settings():
    return {
        "enabled": False,
        "provider": "trafficroute",
        "domain": "",
        "id": "",
        "secret": "",
        "extParam": "",
        "ttl": "600",
        "interval": 120,
    }


def load_settings(relay_dir=RELAY_DIR):
    path = Path(relay_dir) / "ddns-settings.json"
    base = default_settings()
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_bytes())
        if isinstance(raw, dict):
            for key in base:
                if key in raw and raw[key] is not None:
                    base[key] = raw[key]
    except (OSError, ValueError):
        pass
    return base


def _yaml_str(value):
    return json.dumps(str(value or ""), ensure_ascii=False)


def render_yaml(cfg, relay_dir=RELAY_DIR):
    relay_dir = Path(relay_dir)
    script = relay_dir / "ddns_manager.py"
    if not script.exists():
        script = Path(__file__).resolve()
    py_exe = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    cmd = f'{py_exe} -B "{script}" active-ipv6'
    domain = cfg["domain"].strip()
    lines = [
        "dnsconf:",
        f'  - name: {_yaml_str("ps5-portal-ipv6")}',
        "    ipv4:",
        "      enable: false",
        "      gettype: url",
        '      url: ""',
        '      netinterface: ""',
        '      cmd: ""',
        "      domains: []",
        "    ipv6:",
        "      enable: true",
        "      gettype: cmd",
        '      url: ""',
        '      netinterface: ""',
        f"      cmd: {_yaml_str(cmd)}",
        '      ipv6reg: ""',
        "      domains:",
        f"        - {_yaml_str(domain)}",
        "    dns:",
        f'      name: {_yaml_str(cfg["provider"])}',
        f'      id: {_yaml_str(cfg["id"])}',
        f'      secret: {_yaml_str(cfg["secret"])}',
        f'      extparam: {_yaml_str(cfg.get("extParam", ""))}',
        f'    ttl: {_yaml_str(cfg.get("ttl", "600"))}',
        '    httpinterface: ""',
        "notallowwanaccess: true",
        'lang: "zh"',
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def _mask_secret(secret):
    if not secret:
        return ""
    if len(secret) <= 4:
        return "••••"
    return "••••••" + secret[-4:]


def _uid():
    return os.getuid()


def service_info():
    try:
        res = subprocess.run(
            ["/bin/launchctl", "list", LABEL],
            capture_output=True, text=True, timeout=3,
        )
        if res.returncode != 0:
            return {"loaded": False, "running": False, "pid": None}
        pid = None
        m = re.search(r'"PID"\s*=\s*(\d+);', res.stdout)
        if m:
            pid = int(m.group(1))
        return {"loaded": True, "running": pid is not None, "pid": pid}
    except (OSError, subprocess.SubprocessError):
        return {"loaded": False, "running": False, "pid": None}


def _trim_log(log_path):
    try:
        if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
            data = log_path.read_bytes()[-128 * 1024:]
            nl = data.find(b"\n")
            if nl != -1:
                data = data[nl + 1:]
            _atomic_write(log_path, data, mode=0o600)
    except OSError:
        pass


def tail_log(relay_dir=RELAY_DIR, limit=8):
    log_path = Path(relay_dir) / "ddns-go.log"
    if not log_path.exists():
        return []
    try:
        data = log_path.read_bytes()[-32768:].decode("utf-8", "replace")
    except OSError:
        return []
    lines = [line.strip() for line in data.splitlines() if line.strip()]
    return lines[-limit:]


def _write_plist(binary, yaml_path, log_path, interval):
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [
            str(binary),
            "-noweb",
            "-c", str(yaml_path),
            "-f", str(int(interval)),
            "-cacheTimes", "1",
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 20,
        "Umask": 63,
        "WorkingDirectory": str(yaml_path.parent),
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    _atomic_write(PLIST_PATH, plistlib.dumps(plist, fmt=plistlib.FMT_XML), mode=0o600)


def stop_service(remove_plist=False):
    domain_target = f"gui/{_uid()}"
    subprocess.run(
        ["/bin/launchctl", "bootout", f"{domain_target}/{LABEL}"],
        capture_output=True, text=True, timeout=6,
    )
    if remove_plist and PLIST_PATH.exists():
        try:
            PLIST_PATH.unlink()
        except OSError:
            pass


def start_or_restart_service(cfg, relay_dir=RELAY_DIR):
    binary = find_binary()
    if not binary:
        raise Problem("未检测到 ddns-go 程序，请先运行安装脚本。")
    relay_dir = Path(relay_dir)
    yaml_path = relay_dir / "ddns-go.yaml"
    log_path = relay_dir / "ddns-go.log"
    _trim_log(log_path)
    _atomic_write(yaml_path, render_yaml(cfg, relay_dir), mode=0o600)
    _write_plist(binary, yaml_path, log_path, cfg.get("interval", 120))
    domain_target = f"gui/{_uid()}"
    # Reload cleanly so changed interval/config takes effect immediately and triggers RunOnce().
    subprocess.run(
        ["/bin/launchctl", "bootout", f"{domain_target}/{LABEL}"],
        capture_output=True, text=True, timeout=6,
    )
    boot = subprocess.run(
        ["/bin/launchctl", "bootstrap", domain_target, str(PLIST_PATH)],
        capture_output=True, text=True, timeout=8,
    )
    if boot.returncode != 0:
        # Fallback if service remained loaded
        kick = subprocess.run(
            ["/bin/launchctl", "kickstart", "-k", f"{domain_target}/{LABEL}"],
            capture_output=True, text=True, timeout=8,
        )
        if kick.returncode != 0:
            raise Problem(f"启动 ddns-go 后台服务失败：{(boot.stderr or kick.stderr or '').strip()}")


def is_configured(cfg):
    provider = PROVIDER_MAP.get(cfg.get("provider", ""))
    if not provider:
        return False
    if not DOMAIN_RE.fullmatch((cfg.get("domain") or "").strip()):
        return False
    if provider["idRequired"] and not (cfg.get("id") or "").strip():
        return False
    if not (cfg.get("secret") or "").strip():
        return False
    return True


def status(relay_dir=RELAY_DIR, check_dns=True):
    relay_dir = Path(relay_dir)
    binary = find_binary()
    cfg = load_settings(relay_dir)
    svc = service_info()
    configured = is_configured(cfg)
    domain = (cfg.get("domain") or "").strip()
    current_v6 = active_ipv6(relay_dir)
    resolved = resolve_aaaa(domain) if (check_dns and domain) else []
    provider = PROVIDER_MAP.get(cfg.get("provider", ""), PROVIDERS[0])

    if not binary:
        sync_state = "uninstalled"
        sync_message = "未安装 ddns-go 组件"
    elif not configured:
        sync_state = "unconfigured"
        sync_message = "填入域名与 DNS 凭据后即可启用自动更新"
    elif not cfg.get("enabled"):
        sync_state = "disabled"
        sync_message = "已配置但未开启后台同步"
    elif not svc["running"]:
        sync_state = "stopped"
        sync_message = "后台同步服务未运行，请点击立即同步或重新开启"
    elif current_v6 and current_v6 in resolved:
        sync_state = "synced"
        sync_message = "域名 AAAA 记录已与本机公网 IPv6 一致"
    elif resolved:
        sync_state = "mismatch"
        sync_message = f"公网 DNS 当前解析为 {resolved[0]}，等待生效或重试同步"
    else:
        sync_state = "unresolved"
        sync_message = "尚未查到公网 AAAA 记录，请检查日志与 DNS 权限"

    return {
        "installed": binary is not None,
        "version": binary_version(binary),
        "enabled": bool(cfg.get("enabled")),
        "running": bool(svc["running"]),
        "pid": svc["pid"],
        "configured": configured,
        "provider": provider["id"],
        "providerName": provider["name"],
        "domain": domain,
        "id": cfg.get("id", ""),
        "hasSecret": bool(cfg.get("secret")),
        "secretMask": _mask_secret(cfg.get("secret", "")),
        "extParam": cfg.get("extParam", ""),
        "ttl": str(cfg.get("ttl", "600")),
        "interval": int(cfg.get("interval", 120)),
        "activeIpv6": current_v6,
        "resolvedIpv6": resolved,
        "syncState": sync_state,
        "syncMessage": sync_message,
        "recentLogs": tail_log(relay_dir, limit=8),
        "providers": PROVIDERS,
    }


def save_config(payload, relay_dir=RELAY_DIR):
    if not isinstance(payload, dict):
        raise Problem("配置参数格式不正确。")
    relay_dir = Path(relay_dir)
    with _locked(relay_dir):
        current = load_settings(relay_dir)
        provider_id = str(payload.get("provider", current["provider"])).strip()
        if provider_id not in PROVIDER_MAP:
            raise Problem("不支持的 DNS 服务商。")
        provider = PROVIDER_MAP[provider_id]

        domain = str(payload.get("domain", current["domain"])).strip().lower().rstrip(".")
        if domain and not DOMAIN_RE.fullmatch(domain):
            raise Problem("域名格式不正确（示例：ps5.example.com，无需 http://）。")

        key_id = str(payload.get("id", current["id"])).strip()
        new_secret = payload.get("secret")
        if new_secret is None or str(new_secret).strip() == "":
            secret = current.get("secret", "")
        else:
            secret = str(new_secret).strip()
        if len(key_id) > 256 or len(secret) > 512:
            raise Problem("凭据长度超出允许范围。")

        ext_param = str(payload.get("extParam", current.get("extParam", ""))).strip()
        if len(ext_param) > 256:
            raise Problem("扩展参数过长。")

        ttl_raw = str(payload.get("ttl", current.get("ttl", "600"))).strip()
        if not ttl_raw.isdigit() or not (60 <= int(ttl_raw) <= 86400):
            raise Problem("TTL 需为 60 至 86400 之间的整数（秒）。")

        try:
            interval = int(payload.get("interval", current.get("interval", 120)))
        except (ValueError, TypeError):
            raise Problem("同步周期需为 60 至 3600 之间的整数（秒）。") from None
        if not (60 <= interval <= 3600):
            raise Problem("同步周期需为 60 至 3600 之间的整数（秒）。")

        enabled = bool(payload.get("enabled", current["enabled"]))
        updated = {
            "enabled": enabled,
            "provider": provider_id,
            "domain": domain,
            "id": key_id,
            "secret": secret,
            "extParam": ext_param,
            "ttl": ttl_raw,
            "interval": interval,
        }

        if enabled:
            if not domain:
                raise Problem("开启自动同步前请先填写要绑定的子域名。")
            if provider["idRequired"] and not key_id:
                raise Problem(f"{provider['name']} 需要填写 {provider['idLabel']}。")
            if not secret:
                raise Problem(f"{provider['name']} 需要填写 {provider['secretLabel']}。")

        _atomic_write(relay_dir / "ddns-settings.json", (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
        if enabled:
            start_or_restart_service(updated, relay_dir)
            time.sleep(1.5)
        else:
            stop_service(remove_plist=True)
            yaml_path = relay_dir / "ddns-go.yaml"
            if is_configured(updated):
                _atomic_write(yaml_path, render_yaml(updated, relay_dir), mode=0o600)

    return status(relay_dir, check_dns=True)


def sync_now(relay_dir=RELAY_DIR):
    relay_dir = Path(relay_dir)
    with _locked(relay_dir):
        cfg = load_settings(relay_dir)
        if not is_configured(cfg):
            raise Problem("请先填写域名和 DNS 凭据并保存，再执行同步。")
        if not cfg.get("enabled"):
            cfg["enabled"] = True
            _atomic_write(relay_dir / "ddns-settings.json", (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
        start_or_restart_service(cfg, relay_dir)
    # Give ddns-go a moment to run its immediate startup RunOnce() cycle.
    time.sleep(2.5)
    return status(relay_dir, check_dns=True)


def main(argv):
    if argv == ["active-ipv6"]:
        ip = active_ipv6()
        if not ip:
            sys.exit("未找到可用的公网 IPv6 地址")
        print(ip)
        return
    if argv == ["status"]:
        print(json.dumps(status(), ensure_ascii=False))
        return
    if argv == ["sync"]:
        print(json.dumps(sync_now(), ensure_ascii=False))
        return
    if argv == ["stop"]:
        with _locked(RELAY_DIR):
            cfg = load_settings(RELAY_DIR)
            cfg["enabled"] = False
            _atomic_write(RELAY_DIR / "ddns-settings.json", (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
            stop_service(remove_plist=True)
        print(json.dumps(status(), ensure_ascii=False))
        return
    if argv == ["save"]:
        payload = json.loads(sys.stdin.read(16384))
        print(json.dumps(save_config(payload), ensure_ascii=False))
        return
    raise Problem("用法：status | active-ipv6 | sync | stop | save")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Problem as exc:
        sys.exit(str(exc))
