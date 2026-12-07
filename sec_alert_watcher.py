import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from collections import defaultdict

ENV_PATH = "/home/ubuntu/one-master-ai/.env"
CONTAINER = "one-master-ai-backend-1"
FAIL_WINDOW_SECONDS = 120
FAIL_THRESHOLD = 3


def load_env(path: str) -> dict[str, str]:
    data = {}
    if not os.path.exists(path):
        return data
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip("\x27\"")
    return data


env = load_env(ENV_PATH)
BOT_TOKEN = (
    env.get("NOTIF_TELEGRAM_BOT_TOKEN")
    or os.getenv("NOTIF_TELEGRAM_BOT_TOKEN")
    or ""
).strip()
CHAT_ID = (
    env.get("NOTIF_TELEGRAM_ADMIN_CHAT_ID")
    or os.getenv("NOTIF_TELEGRAM_ADMIN_CHAT_ID")
    or env.get("TOPUP_TELEGRAM_ADMIN_CHAT_ID")
    or ""
).strip()

if not BOT_TOKEN or not CHAT_ID:
    raise SystemExit("BOT_TOKEN atau ADMIN_CHAT_ID tidak ditemukan di .env")

fail_tracker: dict[str, list[float]] = defaultdict(list)
last_alert_ts: dict[str, float] = {}


def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=10):
            pass
    except Exception as exc:
        print("Gagal kirim alert Telegram:", exc, flush=True)


def extract_ip(line: str) -> str:
    m = re.search(r"\bip=([^\s,]+)", line)
    if m:
        return m.group(1)
    for match in re.finditer(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", line):
        ip_candidate = match.group(1)
        if ip_candidate.startswith("127.") or re.match(r"^172\.(1[6-9]|2\d|3[0-1])\.", ip_candidate):
            continue
        return ip_candidate
    return "internal/unknown"


def should_send_cooldown(key: str, cooldown_sec: float = 60.0) -> bool:
    now = time.monotonic()
    prev = last_alert_ts.get(key, 0.0)
    if now - prev < cooldown_sec:
        return False
    last_alert_ts[key] = now
    return True


def is_uvicorn_access_log(line: str) -> bool:
    return bool(re.search(r"\"(?:GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+[^\"]+\s+HTTP/1\.[01]\"\s+\d{3}", line))


def is_suspicious_line(line: str) -> bool:
    if is_uvicorn_access_log(line):
        return False
    low = line.lower()
    if any(ok in low for ok in ("auth_admin_login", "login sukses", "login berhasil", "login_success")):
        return False
    suspicious_markers = [
        "path_traversal",
        "sql_injection",
        "xss_attempt",
        "brute_force",
        "suspicious_activity",
        "security_anomaly",
        "privilege_escalation",
        "blocked_malicious",
    ]
    return any(marker in low for marker in suspicious_markers)


proc = subprocess.Popen(
    ["docker", "logs", "-f", "--tail", "0", CONTAINER],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)

for raw_line in proc.stdout:
    line = raw_line.strip()
    if not line:
        continue
    low = line.lower()
    if any(k in low for k in ("auth_login_failed", "login_failed", "gagal login")):
        ip = extract_ip(line)
        now = time.monotonic()
        attempts = [t for t in fail_tracker[ip] if now - t < FAIL_WINDOW_SECONDS]
        attempts.append(now)
        fail_tracker[ip] = attempts
        if len(attempts) > FAIL_THRESHOLD and should_send_cooldown(f"fail:{ip}", 60.0):
            send_telegram(
                f"🚨 [OM.AI Alert] Gagal Login > {FAIL_THRESHOLD}x ({len(attempts)}x dalam {FAIL_WINDOW_SECONDS}s)\n"
                f"IP: {ip}\n"
                f"Detail: {line}"
            )
        continue
    if is_suspicious_line(line):
        ip = extract_ip(line)
        if should_send_cooldown(f"sus:{ip}", 60.0):
            send_telegram(
                f"⚠️ [OM.AI Alert] Aktivitas Mencurigakan / Berbahaya Terdeteksi\n"
                f"IP: {ip}\n"
                f"Detail: {line}"
            )
