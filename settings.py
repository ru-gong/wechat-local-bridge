"""Deployment settings read from config.json (next to this file) and environment variables.

Nothing here logs or returns secrets. Conversation lists are re-read on every call,
so editing config.json takes effect without a restart. The device serial is resolved
once per process (restart the service after changing it).
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")


def load():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def adb_serial():
    """ADB device serial: env ADB_SERIAL, else config "adb_serial", else "" (adb default device)."""
    v = os.environ.get("ADB_SERIAL")
    if v is None or not v.strip():
        v = load().get("adb_serial", "")
    return str(v or "").strip()


def adb_selector_args():
    """['-s', serial] when a serial is configured, otherwise [] (single connected device)."""
    s = adb_serial()
    return ["-s", s] if s else []


def name_list(key):
    v = load().get(key, [])
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [str(x) for x in v if isinstance(x, str) and x.strip()]


def links_allowed_conversations():
    return name_list("links_allowed_conversations")


def inventory_read_conversations():
    """Group conversations that use the per-message inventory reader (exact name match)."""
    return name_list("inventory_read_conversations")


def strict_read_conversations():
    """Conversations read with the strict read contract (exact name match)."""
    return name_list("strict_read_conversations")


def launchd_label(kind):
    """kind: service | scrcpy | keepalive | clipwatcher."""
    labels = load().get("launchd_labels") or {}
    v = labels.get(kind) if isinstance(labels, dict) else None
    return str(v).strip() if isinstance(v, str) and v.strip() else "com.wechat-lan-service." + kind


def runtime_home():
    """Directory that holds bin/ (helper scripts), asr/ (voice capture) and captured/ (link log)."""
    v = os.environ.get("WECHAT_LAN_HOME") or load().get("runtime_home") or "~/adb-wechat"
    return os.path.expanduser(str(v))


def voice_capture_script():
    v = os.environ.get("VOICE_CAPTURE_SCRIPT") or load().get("voice_capture_script")
    if isinstance(v, str) and v.strip():
        return os.path.expanduser(v.strip())
    return os.path.join(runtime_home(), "asr", "capture-voice.sh")


def type_text_script():
    v = os.environ.get("TYPE_TEXT_SCRIPT") or load().get("type_text_script")
    if isinstance(v, str) and v.strip():
        return os.path.expanduser(v.strip())
    return os.path.join(runtime_home(), "bin", "type-text.sh")


def links_log():
    v = load().get("links_log")
    if isinstance(v, str) and v.strip():
        return os.path.expanduser(v.strip())
    return os.path.join(runtime_home(), "captured", "links.log")
