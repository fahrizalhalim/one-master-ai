"""Penjadwalan otomatis (Cron/Interval WIT) per pengguna untuk automasi OM.AI."""

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.models.automation import AutomationWorkflow
from app.models.database import SessionLocal
from app.models.user import User
from app.services.token_service import purge_expired_token_reservations

logger = logging.getLogger(__name__)

WIT_TZ = ZoneInfo("Asia/Jayapura")
SCHEDULE_STATE_PATH = Path("/app/storage/automation_schedules.json")

SCHEDULE_PRESETS: dict[str, dict[str, Any]] = {
    "hourly": {"label": "Setiap 1 Jam (menit :00 WIT)", "type": "hourly", "minute": 0},
    "6h": {"label": "Setiap 6 Jam (00, 06, 12, 18 WIT)", "type": "every_hours", "hours": 6, "minute": 0},
    "d07": {"label": "Harian pukul 07:00 WIT", "type": "daily", "hour": 7, "minute": 0},
    "d12": {"label": "Harian pukul 12:00 WIT", "type": "daily", "hour": 12, "minute": 0},
    "d18": {"label": "Harian pukul 18:00 WIT", "type": "daily", "hour": 18, "minute": 0},
    "w1": {"label": "Mingguan (Setiap Senin 08:00 WIT)", "type": "weekly", "weekday": 0, "hour": 8, "minute": 0},
}

_SCHEDULER_TASK: asyncio.Task | None = None
_LAST_TOKEN_PURGE_AT: datetime | None = None


def _load_schedules() -> dict[str, dict[str, Any]]:
    if not SCHEDULE_STATE_PATH.exists():
        return {}
    try:
        data = json.loads(SCHEDULE_STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_schedules(data: dict[str, dict[str, Any]]) -> None:
    SCHEDULE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SCHEDULE_STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SCHEDULE_STATE_PATH)


def get_user_workflow_schedule(user_id: str, workflow_id: str) -> dict[str, Any] | None:
    key = f"{user_id}:{workflow_id}"
    entry = _load_schedules().get(key)
    return entry if isinstance(entry, dict) and entry.get("enabled") else None


def set_user_workflow_schedule(
    user_id: str,
    workflow_id: str,
    chat_id: int,
    preset_code: str,
) -> dict[str, Any] | None:
    all_sched = _load_schedules()
    key = f"{user_id}:{workflow_id}"
    if preset_code == "off":
        all_sched.pop(key, None)
        _save_schedules(all_sched)
        return None

    preset = SCHEDULE_PRESETS.get(preset_code)
    if preset is None:
        raise ValueError("Preset jadwal tidak dikenal.")

    entry = {
        "user_id": str(user_id),
        "workflow_id": str(workflow_id),
        "chat_id": int(chat_id),
        "preset": preset_code,
        "label": preset["label"],
        "rule": preset,
        "enabled": True,
        "last_slot": "",
        "updated_at": datetime.now(WIT_TZ).isoformat(),
    }
    all_sched[key] = entry
    _save_schedules(all_sched)
    return entry


def set_custom_daily_schedule(
    user_id: str,
    workflow_id: str,
    chat_id: int,
    hour: int,
    minute: int,
) -> dict[str, Any]:
    all_sched = _load_schedules()
    key = f"{user_id}:{workflow_id}"
    hh = f"{hour:02d}"
    mm = f"{minute:02d}"
    entry = {
        "user_id": str(user_id),
        "workflow_id": str(workflow_id),
        "chat_id": int(chat_id),
        "preset": f"custom_{hh}{mm}",
        "label": f"Harian pukul {hh}:{mm} WIT",
        "rule": {"type": "daily", "hour": hour, "minute": minute},
        "enabled": True,
        "last_slot": "",
        "updated_at": datetime.now(WIT_TZ).isoformat(),
    }
    all_sched[key] = entry
    _save_schedules(all_sched)
    return entry


def remove_workflow_schedules(workflow_id: str) -> None:
    all_sched = _load_schedules()
    filtered = {k: v for k, v in all_sched.items() if not k.endswith(f":{workflow_id}")}
    if len(filtered) != len(all_sched):
        _save_schedules(filtered)


def _matches_now(rule: dict[str, Any], now_wit: datetime) -> tuple[bool, str]:
    rtype = str(rule.get("type") or "")
    slot = now_wit.strftime("%Y-%m-%d %H:%M")
    if rtype == "hourly":
        return (now_wit.minute == int(rule.get("minute", 0))), slot
    if rtype == "every_hours":
        step_h = max(1, int(rule.get("hours", 6)))
        return (now_wit.hour % step_h == 0 and now_wit.minute == int(rule.get("minute", 0))), slot
    if rtype == "daily":
        return (
            now_wit.hour == int(rule.get("hour", 7)) and now_wit.minute == int(rule.get("minute", 0))
        ), slot
    if rtype == "weekly":
        return (
            now_wit.weekday() == int(rule.get("weekday", 0))
            and now_wit.hour == int(rule.get("hour", 8))
            and now_wit.minute == int(rule.get("minute", 0))
        ), slot
    return False, slot


async def _run_scheduled_entry(entry: dict[str, Any]) -> None:
    from app.api.routes_automation import AutomationExecuteRequest, execute_automation_workflow
    from app.api.routes_telegram_central import (
        _build_automation_result_html_chunks,
        _format_automation_result_data,
        _send_automation_html_chunks,
    )
    import html

    user_id = str(entry.get("user_id") or "")
    workflow_id = str(entry.get("workflow_id") or "")
    chat_id = int(entry.get("chat_id") or 0)
    if not user_id or not workflow_id or not chat_id:
        return

    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        wf = db.get(AutomationWorkflow, workflow_id)
        if user is None or not user.is_active or wf is None or not wf.is_active or not wf.is_published:
            return

        result = await execute_automation_workflow(
            workflow_id,
            AutomationExecuteRequest(input_data={}),
            current_user=user,
            db=db,
        )
        execution = result.get("execution") or {}
        tok_usage = result.get("token_usage") or {}
        used_tok = int(tok_usage.get("total_tokens") or 0)
        tok_inline = f" | 🪙 {used_tok:,} token" if used_tok > 0 else ""
        status = execution.get("status", "unknown")
        dur_ms = execution.get("duration_ms")
        dur_inline = f" | ⏱️ {round(dur_ms / 1000, 2)} detik" if isinstance(dur_ms, (int, float)) else ""
        wf_safe = html.escape(str(wf.name))
        sched_label = html.escape(str(entry.get("label") or "Terjadwal"))

        if status == "completed" and result.get("success"):
            header_html = (
                f"⏰ <b>{wf_safe}</b>\n"
                f"Jadwal: {sched_label}{dur_inline}{tok_inline}\n"
                "━━━━━━━━━━━━━━"
            )
            body_txt = (
                _format_automation_result_data(execution["result_data"], max_len=12000)
                if execution.get("result_data") is not None
                else ""
            )
            chunks = _build_automation_result_html_chunks(header_html, body_txt)
            await _send_automation_html_chunks(chat_id, chunks)
    except Exception as exc:
        logger.warning("Scheduled automation %s failed: %s", workflow_id, exc)
        err_detail = str(getattr(exc, "detail", None) or exc)
        if any(k in err_detail.lower() for k in ("kuota", "saldo", "top up", "token tidak cukup", "limit")):
            set_user_workflow_schedule(user_id, workflow_id, chat_id, "off")
            try:
                from app.api.routes_telegram_central import _send_message
                await _send_message(
                    chat_id,
                    f"⏸️ Jadwal otomatis dijeda karena kuota harian dan saldo Top Up tidak mencukupi.\n"
                    f"Detail: {err_detail}\n\n"
                    "Silakan isi saldo di menu 🪙 Token & TopUp lalu aktifkan kembali jadwalnya.",
                )
            except Exception:
                pass
    finally:
        db.close()


async def _scheduler_loop() -> None:
    global _LAST_TOKEN_PURGE_AT
    while True:
        try:
            now_wit = datetime.now(WIT_TZ)
            all_sched = _load_schedules()
            dirty = False
            due_entries: list[dict[str, Any]] = []
            for key, entry in all_sched.items():
                if not isinstance(entry, dict) or not entry.get("enabled"):
                    continue
                matched, slot = _matches_now(entry.get("rule") or {}, now_wit)
                if matched and entry.get("last_slot") != slot:
                    entry["last_slot"] = slot
                    dirty = True
                    due_entries.append(dict(entry))
            if dirty:
                _save_schedules(all_sched)
            for item in due_entries:
                asyncio.create_task(_run_scheduled_entry(item))

            # Purge reservasi token kadaluarsa setiap 10 menit.
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            if (
                _LAST_TOKEN_PURGE_AT is None
                or (now_utc - _LAST_TOKEN_PURGE_AT).total_seconds() >= 600
            ):
                try:
                    db = SessionLocal()
                    count = purge_expired_token_reservations(db)
                    db.close()
                    if count > 0:
                        logger.info(
                            "Token reservation purge: %d reservasi kadaluarsa dibatalkan dan direfund.",
                            count,
                        )
                    _LAST_TOKEN_PURGE_AT = now_utc
                except Exception as exc:
                    logger.warning("Token reservation purge error: %s", exc)
        except Exception as exc:
            logger.warning("Automation scheduler tick error: %s", exc)
        await asyncio.sleep(25)


def ensure_automation_scheduler_started() -> None:
    global _SCHEDULER_TASK
    try:
        loop = asyncio.get_running_loop()
        if _SCHEDULER_TASK is None or _SCHEDULER_TASK.done():
            _SCHEDULER_TASK = loop.create_task(_scheduler_loop())
            logger.info("OM.AI Automation Scheduler (WIT) started.")
    except RuntimeError:
        pass
