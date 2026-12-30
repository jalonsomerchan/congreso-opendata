"""Orquesta las capturas: los 403 son una incidencia externa, no una descarga exitosa."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from congreso_http import SOURCE_FORBIDDEN

BLOCKS = ("votaciones", "iniciativas", "intervenciones", "diputados")
DATA = Path("data/congreso")
HEALTH = DATA / "health.json"
BLOCKED_COOLDOWN = timedelta(hours=6)


def iso(value):
    return value.replace(microsecond=0).isoformat()


def read_health(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["sources"]


def read_data_date(block, data_dir):
    path = data_dir / block / "index.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if any(data.get(key) == 0 for key in ("total_votes", "total_datasets", "total_resources")):
        return None
    return data.get("generated_at")


def retry_due(previous, now, manual=False):
    if manual or previous.get("status") != "blocked":
        return True
    when = previous.get("retry_after")
    return not when or datetime.fromisoformat(when) <= now


def update_health(previous, code, now, data_date):
    status = {0: "available", SOURCE_FORBIDDEN: "blocked"}.get(code, "error")
    same = previous.get("status") == status
    result = {
        "status": status,
        "since": previous["since"] if same else iso(now),
        "last_data_update": data_date,
    }
    if status == "blocked":
        result.update(
            http_status=403,
            retry_after=iso(now + BLOCKED_COOLDOWN),
            last_checked=iso(now),
        )
    elif status == "error":
        result["exit_code"] = code
    # Cuando no hay novedades, no se cambian las fechas del índice ni se genera
    # un commit de salud en cada ejecución normal.
    return result


def run_block(block):
    return subprocess.run(
        [sys.executable, f"scripts/crawl_congreso_{block}.py"], check=False
    ).returncode


def orchestrate(*, path=HEALTH, data_dir=DATA, runner=run_block, now=None, manual=False):
    now = now or datetime.now(timezone.utc)
    previous = read_health(path)
    sources = {}
    rows = []
    error = False
    for block in BLOCKS:
        old = previous.get(block, {})
        if not retry_due(old, now, manual):
            sources[block] = {**old, "last_data_update": read_data_date(block, data_dir)}
            rows.append((block, "Bloqueado previamente (HTTP 403). Descarga aplazada."))
            continue
        code = runner(block)
        sources[block] = update_health(old, code, now, read_data_date(block, data_dir))
        if code == SOURCE_FORBIDDEN:
            print(f"::warning::{block}: Congreso devuelve HTTP 403. Datos conservados; no se reintentará durante 6 horas.", flush=True)
            rows.append((block, "Bloqueado por el Congreso (HTTP 403); datos anteriores conservados."))
        elif code == 0:
            rows.append((block, "Fuente consultada correctamente."))
        else:
            error = True
            rows.append((block, f"Error de captura (código {code}); revisar el registro."))
    payload = {"schema_version": 1, "sources": sources}
    if sources != previous or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    summary = [
        "## Estado de las fuentes del Congreso",
        f"Comprobación: {iso(now)}",
        "",
        "| Bloque | Estado de la captura | Últimos datos guardados |",
        "| --- | --- | --- |",
    ]
    for block, label in rows:
        date = sources[block].get("last_data_update") or "Sin datos"
        summary.append(f"| {block} | {label} | {date} |")
    if any(v["status"] == "blocked" for v in sources.values()):
        summary += ["", "**Actualización incompleta: el Congreso ha denegado el acceso.** Se mantienen los datos históricos y se reintentará cuando termine el periodo de espera. No equivale a una actualización de datos correcta."]
    if error:
        summary += ["", "**Error real de captura.** Revisar los registros; el workflow terminará en error."]
    output = "\n".join(summary) + "\n"
    print(output, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(output)
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(orchestrate(manual=os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"))
