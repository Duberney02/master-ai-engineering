#!/usr/bin/env python3
"""Compara OFFLINE la compresión original con la corregida sobre los chunks reales del golden set (Sesión 11).

Sin base de datos, sin red y sin llamadas de IA: renderiza cada componente de los presupuestos relevantes de G1 a G6
con el mismo `render_component_text` que usa la ingesta (el texto que se embebe y se recupera) y aplica las DOS
funciones al mismo texto: `legacy_compress` (la heurística original, copiada aquí solo como referencia de la
comparación) y `compress_chunk` (la vigente).

Mide, por componente, si se conservan el nombre y la descripción, y los tokens antes y después. Una compresión no es
mejor por producir menos tokens: lo importante es que no pierda la identidad de las cifras. Por eso se separan las
líneas ESENCIALES (proyecto, componente, descripción, horas) de las REDUNDANTES (atributos `Tech stack`, `Complexity`
y líneas en blanco).

Uso (dentro de la imagen de pruebas, sin red)::

    docker compose -f docker-compose.verify.yml run --rm --no-deps --entrypoint python api-test \
        scripts/compare_compression_s11.py [--json salida.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.generation.rag.chunking.base import count_tokens  # noqa: E402
from app.generation.rag.chunking.structural import render_component_text  # noqa: E402
from app.generation.rag.quality.augmentation import compress_chunk  # noqa: E402
from app.generation.rag.schemas import Budget, RetrievedChunk  # noqa: E402

GOLDEN_PATH = ROOT / "evals" / "golden_generation_s11.json"
CORPUS_PATH = ROOT / "data" / "budgets_sample.json"

_FIGURE = re.compile(r"\d")
_IDENTIFIER = re.compile(r"\b[A-Z]{2,}(?:[-_][A-Z0-9]+)+\b")


def legacy_compress(content: str) -> str:
    """La heurística ORIGINAL (solo cifras o identificadores por línea). Solo referencia: el servicio no la usa."""
    kept = [line for line in content.splitlines() if _FIGURE.search(line) or _IDENTIFIER.search(line)]
    return "\n".join(kept) if kept else content


def current_compress(content: str) -> str:
    chunk = RetrievedChunk(
        id=1,
        content=content,
        sector="x",
        project_year=2024,
        chunk_type="budget_component",
        distance=0.0,
        budget_id="B",
        document_id=1,
    )
    return compress_chunk(chunk).content


def classify(line: str) -> str:
    """essential | redundant: qué papel cumple una línea del texto renderizado de un componente."""
    stripped = line.strip().lstrip("[").lower()
    if stripped.startswith(("tech stack:", "complexity:")) or not stripped:
        return "redundant"
    return "essential"


def component_row(budget: Budget, component) -> dict:
    raw = render_component_text(budget, component)
    old, new = legacy_compress(raw), current_compress(raw)
    name, desc = f"Component: {component.name}", f"Description: {component.description}"
    lines = raw.splitlines()
    essential = [line for line in lines if classify(line) == "essential"]
    return {
        "budget_id": budget.budget_id,
        "component_id": component.component_id,
        "name": component.name,
        "hours": component.estimated_hours,
        "name_before": name in old.splitlines(),
        "name_after": name in new.splitlines(),
        "description_before": desc in old.splitlines(),
        "description_after": desc in new.splitlines(),
        "tokens_raw": count_tokens(raw),
        "tokens_before": count_tokens(old),
        "tokens_after": count_tokens(new),
        "essential_lost_before": sum(1 for line in essential if line not in old.splitlines()),
        "essential_lost_after": sum(1 for line in essential if line not in new.splitlines()),
        "redundant_removed_after": sum(
            1 for line in lines if classify(line) == "redundant" and line not in new.splitlines()
        ),
    }


def compare() -> dict:
    budgets = {b["budget_id"]: Budget.model_validate(b) for b in json.loads(CORPUS_PATH.read_text(encoding="utf-8"))}
    queries = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["queries"]
    cache: dict[tuple[str, str], dict] = {}
    rows = []
    for query in queries:
        components = []
        for budget_id in query["relevant_budget_ids"]:
            for component in budgets[budget_id].components:
                key = (budget_id, component.component_id)
                cache.setdefault(key, component_row(budgets[budget_id], component))
                components.append(cache[key])
        rows.append({"id": query["id"], "relevant_budget_ids": query["relevant_budget_ids"], "components": components})
    unique = list(cache.values())
    return {"queries": rows, "unique_components": unique, "occurrences": sum(len(r["components"]) for r in rows)}


def summarize(components: list[dict]) -> dict:
    n = len(components)
    return {
        "components": n,
        "names_before": sum(c["name_before"] for c in components),
        "names_after": sum(c["name_after"] for c in components),
        "descriptions_before": sum(c["description_before"] for c in components),
        "descriptions_after": sum(c["description_after"] for c in components),
        "tokens_raw": sum(c["tokens_raw"] for c in components),
        "tokens_before": sum(c["tokens_before"] for c in components),
        "tokens_after": sum(c["tokens_after"] for c in components),
        "essential_lost_before": sum(c["essential_lost_before"] for c in components),
        "essential_lost_after": sum(c["essential_lost_after"] for c in components),
        "redundant_removed_after": sum(c["redundant_removed_after"] for c in components),
    }


def table_row(label: str, components: str, s: dict) -> str:
    return (
        f"| {label} | {components} | {s['names_before']}→{s['names_after']} "
        f"| {s['descriptions_before']}→{s['descriptions_after']} | {s['tokens_raw']} | {s['tokens_before']} "
        f"| {s['tokens_after']} | {s['essential_lost_before']}→{s['essential_lost_after']} "
        f"| {s['redundant_removed_after']} |"
    )


def render_table(result: dict) -> str:
    head = (
        "| Consulta | Componentes | Nombres antes→después | Descripciones antes→después | Tokens sin comprimir | "
        "Tokens original | Tokens corregida | Esenciales perdidas antes→después | Redundantes eliminadas |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
    )
    body = []
    for row in result["queries"]:
        s = summarize(row["components"])
        label = f"{row['id']} ({', '.join(row['relevant_budget_ids'])})"
        body.append(table_row(label, str(s["components"]), s))
    u = summarize(result["unique_components"])
    body.append(table_row("**Únicos**", f"{u['components']} ({result['occurrences']} apariciones)", u))
    return head + "\n".join(body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compara la compresión original y la corregida (offline).")
    parser.add_argument("--json", type=Path, default=None, help="Escribe también el detalle por componente.")
    args = parser.parse_args(argv)
    result = compare()
    print(render_table(result))
    if args.json:
        args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
