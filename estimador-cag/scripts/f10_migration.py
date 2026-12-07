"""Herramientas OFFLINE de la migración de modelos F10: sonda de acceso, expediente, criterios congelados y plan.

Nada aquí llama a un proveedor por sí solo: la sonda recibe la operación de metadatos (`retrieve`) ya construida y su
CLI se niega a ejecutarla sin la autorización explícita del propietario. Un resultado de acceso NUNCA acredita
compatibilidad ni calidad: son tres resultados independientes con su procedencia (`offline`, `historical`, `real`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "evals" / "f10_migration"
ORIGINS = ("offline", "historical", "real")
STATUSES = ("pending", "pass", "fail")


def load(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


# --- Sonda de metadatos (reutiliza `models_retrieve` de scripts/task_recovery_real.py) -------------------------------


async def probe_model_access(
    retrieve: Callable[[str], Awaitable[dict]],
    model: str,
    *,
    provider: str = "openai",
    today: date | None = None,
    origin: str = "simulated",
    authorization_reference: str | None = None,
    custom_base_url: bool = False,
) -> dict:
    """Resultado saneado del acceso al ID exacto: fecha, ID devuelto y estado. Sin cuerpos ni mensajes del proveedor.

    `origin` es `simulated` salvo que quien llama sea el CLI autorizado (`run_real_probe`): un `retrieve` inyectado, por
    ejemplo un fake, NUNCA produce evidencia `real`. Solo `accessible` e `inaccessible` son concluyentes; credenciales,
    límites y fallos de red dejan el acceso `pending`. La compatibilidad y la calidad se informan siempre pendientes:
    los metadatos no las acreditan. La sonda de Anthropic no está implementada: queda pendiente."""
    record = {
        "check": "access",
        "provider": provider,
        "model": model,
        "checked_on": (today or date.today()).isoformat(),
        "origin": origin,
        "authorization_reference": authorization_reference,
        "custom_base_url": custom_base_url,
        "compatibility": "pending",
        "quality": "pending",
    }
    if provider != "openai":
        record.update(status="pending", error_type="ProviderProbeNotImplemented")
        return record
    try:
        found = await retrieve(model)
    except Exception as exc:  # noqa: BLE001 - se clasifica por tipo y nunca se propaga el mensaje del proveedor
        name = type(exc).__name__
        record.update(status="inaccessible" if name == "NotFoundError" else "pending", error_type=name)
        return record
    reported = found.get("id") if isinstance(found, dict) else None
    record.update(status="accessible" if reported == model else "pending", reported_id=reported)
    if reported != model:
        record["error_type"] = "ReportedIdMismatch"
    return record


def access_is_real_evidence(access: dict, candidate: str | None) -> bool:
    """El acceso solo cuenta con procedencia verificable: real, fechada, autorizada, sin URL base alterada, para el
    ID del candidato y con el mismo ID devuelto por el proveedor."""
    return bool(
        access.get("status") == "pass"
        and access.get("origin") == "real"
        and access.get("checked_on")
        and access.get("authorization_reference")
        and access.get("custom_base_url") is False
        and candidate
        and access.get("model") == candidate
        and access.get("reported_id") == candidate
    )


# --- Expediente por tarea -------------------------------------------------------------------------------------


def activation_blockers(task: dict) -> list[str]:
    """Condiciones que impiden activar un sustituto. Solo la evidencia `real` y aprobada levanta el bloqueo:
    el contrato offline y la evidencia histórica son antecedentes, no acreditan el candidato."""
    blockers: list[str] = []
    results = task["results"]
    if not task.get("candidate"):
        blockers.append("sin candidato elegido")
    if not access_is_real_evidence(results["access"], task.get("candidate")):
        blockers.append(
            "acceso al ID sin evidencia real verificable (fecha, autorización, ID devuelto y URL base por defecto)"
        )
    compat = results["compatibility"]["real"]
    if not (compat["status"] == "pass" and compat.get("origin") == "real"):
        blockers.append("compatibilidad sin comprobación real del payload efectivo (el contrato offline no basta)")
    quality = results["quality"]["candidate"]
    if not (quality["status"] == "pass" and quality.get("origin") in {"real", "approved-review"}):
        blockers.append("calidad del candidato sin gates cumplidos (la evidencia histórica no es una reejecución)")
    if task.get("budgeted_route") and not task.get("price", {}).get("verified"):
        blockers.append("tarifa del ID solicitado y de los snapshots esperados sin verificar")
    rollback = task.get("rollback", {})
    if not rollback.get("accredited"):
        blockers.append("sin punto de reversión acreditado (modelo accesible y compatible o retirada controlada)")
    if not task.get("owner_approval"):
        blockers.append("sin aprobación expresa del propietario")
    return blockers


def validate_dossier_shape(dossier: dict) -> list[str]:
    """Errores estructurales: tres resultados independientes con vocabulario y procedencia cerrados."""
    errors = []
    for task in dossier["tasks"]:
        name = task["id"]
        results = task.get("results", {})
        if set(results) != {"access", "compatibility", "quality"}:
            errors.append(f"{name}: faltan resultados independientes")
            continue
        flat = {
            "access": results["access"],
            "compatibility.offline_contract": results["compatibility"]["offline_contract"],
            "compatibility.real": results["compatibility"]["real"],
            "quality.historical": results["quality"]["historical"],
            "quality.candidate": results["quality"]["candidate"],
        }
        for label, item in flat.items():
            if item["status"] not in STATUSES:
                errors.append(f"{name}.{label}: estado inválido")
            if item.get("origin") not in (*ORIGINS, "approved-review", None):
                errors.append(f"{name}.{label}: procedencia inválida")
            if item["status"] == "pass" and not item.get("origin"):
                errors.append(f"{name}.{label}: un resultado sin procedencia no cuenta")
            if item["status"] == "pass" and item.get("origin") == "simulated":
                errors.append(f"{name}.{label}: evidencia simulada marcada como superada")
    return errors


# --- Criterios congelados -------------------------------------------------------------------------------------


def criteria_drift(criteria: dict) -> list[str]:
    """Diferencias entre los criterios congelados y las constantes vigentes de los arneses existentes."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import eval_functional_s11 as functional
    import eval_generation_s11 as generation
    import score_ragas_s11 as ragas

    rag = criteria["rag"]
    live = {
        "d2.max_mean_error": (rag["d2"]["max_mean_error"], functional.MAX_MEAN_ERROR),
        "d2.within_band": (rag["d2"]["within_band"], functional.WITHIN_BAND),
        "d2.min_within_share": (rag["d2"]["min_within_share"], functional.MIN_WITHIN_SHARE),
        "d3.min_recall": (rag["d3"]["min_recall"], functional.MIN_RECALL),
        "d3.min_precision": (rag["d3"]["min_precision"], functional.MIN_PRECISION),
        "ragas.tolerance": (rag["ragas"]["tolerance"], generation.TOLERANCE),
        "ragas.metrics": (tuple(rag["ragas"]["metrics"]), tuple(ragas.METRICS)),
    }
    return [f"{name}: congelado={frozen} vigente={now}" for name, (frozen, now) in live.items() if frozen != now]


def _scored_rows(scores: object) -> tuple[str | None, list[dict]]:
    """(hash del artefacto registrado, filas `{id, scores}`) de un resultado del puntuador de archivo (lista de filas)
    o del gate (`scores.json`). Hash `None` si falta o si las filas no coinciden entre sí."""
    if isinstance(scores, dict):
        return scores.get("samples_artifact_sha256"), list(scores.get("per_query") or [])
    rows = [row for row in scores or [] if isinstance(row, dict)]
    hashes = {row.get("samples_artifact_sha256") for row in rows}
    return (hashes.pop() if len(hashes) == 1 and None not in hashes else None), rows


def _artifact_samples(path: Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(data["samples"] if isinstance(data, dict) else data)


def score_problems(label: str, scores: object, artifact: Path, digest: str) -> list[str]:
    """Motivos por los que `scores` NO acredita la puntuación del artefacto: sin hash o de otro archivo, vacía, con
    filas de otras muestras o incompleta según el criterio vigente del arnés (`incomplete_scores`: todas las métricas
    con valor por muestra, incluidas las de referencia cuando la muestra la tiene)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from eval_ragas_s11 import incomplete_scores

    recorded, rows = _scored_rows(scores)
    if recorded != digest:
        return [f"el resultado del juez {label} no registra el hash del artefacto de muestras puntuadas"]
    samples = _artifact_samples(artifact)
    if not samples or not rows:
        return [f"el juez {label} no produjo puntuaciones (resultado vacío)"]
    if [r.get("id") for r in rows] != [s.get("id") for s in samples]:
        return [f"el juez {label} puntuó otras muestras que las del artefacto"]
    values = [r.get("scores") if isinstance(r.get("scores"), dict) else {} for r in rows]
    # Mismo validador que el gate: solo números finitos (un booleano, un infinito o un texto no es una puntuación).
    return [f"el juez {label}: {problem}" for problem in incomplete_scores(samples, values)]


def validate_judge_comparison(
    record: dict, artifact: Path, baseline_scores: object, candidate_scores: object
) -> list[str]:
    """Un cambio de juez solo es comparable si AMBOS jueces produjeron puntuaciones completas del MISMO archivo de
    muestras (cuyo hash registra su resultado) y una revisión aprobada está atada a ese hash (como el gate semántico).
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    from eval_functional_s11 import sha256_file

    digest = sha256_file(Path(artifact))
    problems = []
    for label, scores in (("base", baseline_scores), ("candidato", candidate_scores)):
        problems += score_problems(label, scores, artifact, digest)
    review = record.get("review") or {}
    complete = all(str(review.get(k, "")).strip() for k in ("reviewer", "date"))
    if review.get("decision") != "accepted" or not complete or review.get("artifact_sha256") != digest:
        problems.append("falta el criterio de aceptación aprobado y atado a ese artefacto")
    return problems


# --- Plan de sustitución --------------------------------------------------------------------------------------


def plan_blockers(plan_task: dict, dossier_task: dict) -> list[str]:
    """Pendientes de un plan: sin valores, gates, reversión o comprobación posterior, o con el expediente bloqueado."""
    pending = []
    for field in ("values_to_change", "gates", "rollback", "post_check"):
        if not plan_task.get(field):
            pending.append(f"plan sin {field}")
    if any(str(v).startswith("<pendiente") for v in (plan_task.get("values_to_change") or {}).values()):
        pending.append("valores a cambiar sin candidato aprobado")
    return pending + activation_blockers(dossier_task)


# --- CLI (nunca se ejecuta sin autorización) ---------------------------------------------------------------------


def _real_deps_class():
    """`RealDeps` del arnés existente. `task_recovery_real` importa `app`, así que además de `scripts/` hace falta la
    raíz del servicio en `sys.path`: ejecutado como `python scripts/f10_migration.py` solo se añade `scripts/`."""
    for path in (str(ROOT), str(ROOT / "scripts")):
        if path not in sys.path:
            sys.path.insert(0, path)
    from task_recovery_real import RealDeps

    return RealDeps


async def run_real_probe(model: str, authorization_reference: str) -> dict:
    """Sonda REAL de OpenAI con el `models_retrieve` del arnés existente; solo la invoca el CLI autorizado."""
    deps = _real_deps_class().production(api_base="http://127.0.0.1:0")  # no llama a nadie al construirse
    return await probe_model_access(
        deps.models_retrieve,
        model,
        origin="real",
        authorization_reference=authorization_reference,
        custom_base_url=False,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sonda de metadatos (models.retrieve) del ID exacto de un modelo de OpenAI."
    )
    parser.add_argument("model")
    args = parser.parse_args(argv)
    reference = os.getenv("F10_PROBE_AUTH_REFERENCE", "").strip()
    if not reference or not os.getenv("OPENAI_API_KEY", "").strip():
        print(
            "Rechazado: la sonda real exige F10_PROBE_AUTH_REFERENCE (autorización del propietario) y credencial.",
            file=sys.stderr,
        )
        return 2
    if os.environ["OPENAI_API_KEY"].startswith("sk-test"):
        print("Rechazado: credencial ficticia.", file=sys.stderr)
        return 2
    if os.getenv("OPENAI_BASE_URL", "").strip():
        print(
            "Rechazado: OPENAI_BASE_URL alterada; la evidencia real exige la URL por defecto del proveedor.",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(asyncio.run(run_real_probe(args.model, reference)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
