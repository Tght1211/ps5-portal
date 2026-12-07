"""Select the active macOS interface carrying a stable global IPv6 address."""
import ipaddress
import os
import subprocess

GLOBAL = ipaddress.IPv6Network("2000::/3")
INVALID = {"temporary", "deprecated", "tentative", "duplicated", "detached", "optimistic"}


def _addresses(interface):
    for line in interface.splitlines():
        words = line.split()
        if len(words) < 2 or words[0] != "inet6" or INVALID.intersection(words):
            continue
        if any(flag in words and words.index(flag) + 1 < len(words)
               and words[words.index(flag) + 1] in {"0", "0s"}
               for flag in ("pltime", "vltime")):
            continue
        try:
            address = ipaddress.IPv6Address(words[1].split("%")[0])
        except ValueError:
            continue
        if address.is_global and address in GLOBAL:
            yield str(address)


SKIP_PREFIXES = ("lo", "utun", "awdl", "llw", "anpi", "gif", "stf", "bridge", "ap", "feth", "vmenet", "iptap", "pktap", "XHC")


def _preferred_interfaces():
    preferred = []
    for cmd in (["/sbin/route", "-n", "get", "-inet6", "default"], ["/sbin/route", "-n", "get", "default"]):
        try:
            out = subprocess.check_output(cmd, text=True, timeout=2, env={**os.environ, "LC_ALL": "C"}, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in out.splitlines():
            if line.strip().startswith("interface:"):
                name = line.split(":", 1)[1].strip()
                if name and not name.startswith(SKIP_PREFIXES) and name not in preferred:
                    preferred.append(name)
                break
    return preferred


def active_ipv6_interface():
    """Return (interface name, ifconfig text) for the first usable global IPv6."""
    raw = subprocess.check_output(["/sbin/ifconfig", "-l"], text=True, timeout=3)
    all_names = [n for n in raw.split() if not n.startswith(SKIP_PREFIXES)]
    ordered = []
    for name in _preferred_interfaces() + all_names:
        if name in all_names and name not in ordered:
            ordered.append(name)
    candidates = []
    for name in ordered:
        interface = subprocess.run(["/sbin/ifconfig", "-L", name], capture_output=True,
                                   text=True, timeout=3,
                                   env={**os.environ, "LC_ALL": "C"})
        if interface.returncode:
            continue
        text = interface.stdout
        if "status: active" not in text:
            continue
        addresses = list(_addresses(text))
        if addresses:
            return name, text
        candidates.append((name, text))
    if candidates:
        raise ValueError("当前活动网络接口没有稳定的公网 IPv6 地址")
    raise ValueError("没有找到活动网络接口")
