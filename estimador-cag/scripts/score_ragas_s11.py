#!/usr/bin/env python3
"""Puntúa muestras de generación con RAGAS (Sesión 11). ÚNICO módulo que importa `ragas`.

La recolección de muestras (`eval_ragas_s11.py --collect-only`) necesita la aplicación y la base de datos; la puntuación
solo necesita `ragas` y una clave de LLM. Mantenerlas separadas deja el resto de scripts (y las pruebas) sin importar
`ragas`, una dependencia pesada que arrastra `langchain` y que podría chocar con el lock de la aplicación: si lo hace,
este puntuador se ejecuta en un servicio de verificación propio sin tocar nada más.

Una MUESTRA es un objeto JSON::

    {"id": "G1", "user_input": "...", "response": "...", "retrieved_contexts": ["..."], "reference": "..." | null}

Las cuatro métricas son faithfulness, answer_relevancy, context_precision y context_recall; las dos últimas exigen
`reference` (ground truth). Las muestras sin referencia solo se puntúan con las dos primeras.

Uso (necesita `OPENAI_API_KEY` real: el juez de RAGAS es un LLM)::

    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \
        scripts/score_ragas_s11.py evals/ragas_samples_s11.json --out /tmp/scores.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from collections.abc import Sequence
from pathlib import Path

METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
# Las que no necesitan `ground_truth` (las únicas posibles en el modo monitor, sin referencia).
REFERENCE_FREE = ("faithfulness", "answer_relevancy")
JUDGE_MODEL = os.getenv("RAGAS_JUDGE_MODEL", "gpt-4o-mini")
EMBEDDING_MODEL = os.getenv("RAGAS_EMBEDDING_MODEL", "text-embedding-3-small")
# Límites operativos (RAGAS 0.3.1): `max_workers` = solicitudes concurrentes en vuelo; `max_retries` = INTENTOS
# totales por operación (tenacity `stop_after_attempt`: 2 es un intento y un reintento); `timeout` = segundos por
# solicitud (se vuelca en `request_timeout` del LLM y de los embeddings). El SDK de OpenAI reintenta por su cuenta (por
# defecto 2): aquí se fija en 0 para que RAGAS sea la única capa que reintenta y el máximo sea 2 solicitudes por
# operación. NO son un límite de gasto: acotan la amplificación por reintentos y la concurrencia, no el consumo total.
RAGAS_RUN_CONFIG = {"max_workers": 2, "max_retries": 2, "timeout": 120}
SDK_MAX_RETRIES = 0
# Compatibilidad del juez con modelos que rechazan `temperature` (p. ej. gpt-6-luna: «Only the default (1) value is
# supported», 400 `unsupported_value`). Sin estas variables el juez se comporta exactamente como antes.
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def judge_options() -> dict:
    """Configuración de compatibilidad del juez, leída del entorno al construirlo (no al importar).

    `RAGAS_SEND_TEMPERATURE=false` omite `temperature` en TODAS las solicitudes del juez; `RAGAS_REASONING_EFFORT`
    (sin definir o vacío = no se envía) añade `reasoning_effort` a Chat Completions."""
    send = os.getenv("RAGAS_SEND_TEMPERATURE", "true").strip().lower() not in {"false", "0", "no", "off"}
    effort = os.getenv("RAGAS_REASONING_EFFORT", "").strip().lower() or None
    if effort is not None and effort not in REASONING_EFFORTS:
        raise ValueError(f"RAGAS_REASONING_EFFORT inválido: {effort!r} (válidos: {', '.join(REASONING_EFFORTS)})")
    return {"send_temperature": send, "reasoning_effort": effort}


def build_judge_llm(model: str | None = None, **client_options):
    """`ChatOpenAI` del juez. Por defecto, el mismo que antes (`temperature=0`, sin reintentos del SDK).

    Con `send_temperature=False` devuelve una subclase mínima: RAGAS reasigna `llm.temperature` (1e-8) en CADA llamada
    (`LangchainLLMWrapper.generate_text`/`agenerate_text`), así que construir el cliente sin temperatura no basta; la
    subclase la quita del payload final. No hay interfaz pública que lo permita (`disabled_params` solo filtra los
    kwargs de la salida estructurada, no el payload). DEPENDENCIA PRIVADA: sobrescribe `ChatOpenAI._get_request_payload`
    (langchain-openai 1.8.5), que usan `_generate`, `_agenerate`, `_stream` y `_astream`; si una versión futura lo
    renombra, `tests/test_judge_compat_s11.py` falla en lugar de enviar la temperatura en silencio.

    `client_options` se reenvía al constructor (las pruebas inyectan un transporte HTTP simulado)."""
    from langchain_openai import ChatOpenAI

    options = judge_options()
    model = model or JUDGE_MODEL
    extra = {"reasoning_effort": options["reasoning_effort"]} if options["reasoning_effort"] else {}
    if options["send_temperature"]:
        return ChatOpenAI(model=model, temperature=0, max_retries=SDK_MAX_RETRIES, **extra, **client_options)

    class ChatOpenAIWithoutTemperature(ChatOpenAI):
        def _get_request_payload(self, input_, *, stop=None, **kwargs):  # noqa: ANN001
            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            payload.pop("temperature", None)
            return payload

    return ChatOpenAIWithoutTemperature(model=model, max_retries=SDK_MAX_RETRIES, **extra, **client_options)


def has_real_key() -> bool:
    """True si `OPENAI_API_KEY` parece real (el juez de RAGAS es un LLM): vacía o `sk-test*` es una clave ficticia."""
    key = os.getenv("OPENAI_API_KEY", "")
    return bool(key) and not key.startswith("sk-test")


def _number(value: object) -> float | None:
    """Puntuación como `float`, o `None` si RAGAS no pudo calcularla (NaN)."""
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else round(number, 4)


def score_samples(
    samples: list[dict], metrics: Sequence[str] = METRICS, usage: dict | None = None
) -> list[dict[str, float | None]]:
    """Una fila `{métrica: puntuación}` por muestra, en el orden de entrada.

    Las métricas que necesitan `reference` se omiten para las muestras sin ella (las filas pueden diferir en claves).

    Con `usage` (un diccionario del llamante, sin estado global) RAGAS cuenta los tokens que la API REPORTA en cada
    respuesta del juez y se acumulan en `usage["input_tokens"]`/`["output_tokens"]`. Son tokens observados en las
    respuestas, no facturación; los embeddings de `answer_relevancy` no se cuentan. Sin `usage` el comportamiento es el
    de siempre (no se registra nada).
    """
    unknown = set(metrics) - set(METRICS)
    if unknown:
        raise ValueError(f"métricas desconocidas: {sorted(unknown)}")

    from langchain_openai import OpenAIEmbeddings
    from ragas import EvaluationDataset, evaluate
    from ragas.cost import get_token_usage_for_openai
    from ragas.dataset_schema import SingleTurnSample
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import answer_relevancy, context_precision, context_recall, faithfulness
    from ragas.run_config import RunConfig

    available = {
        "faithfulness": faithfulness,
        "answer_relevancy": answer_relevancy,
        "context_precision": context_precision,
        "context_recall": context_recall,
    }
    llm = LangchainLLMWrapper(build_judge_llm())
    embeddings = LangchainEmbeddingsWrapper(OpenAIEmbeddings(model=EMBEDDING_MODEL, max_retries=SDK_MAX_RETRIES))
    run_config = RunConfig(**RAGAS_RUN_CONFIG)

    counting = {"token_usage_parser": get_token_usage_for_openai} if usage is not None else {}
    rows: list[dict[str, float | None]] = [{} for _ in samples]
    with_reference = [i for i, sample in enumerate(samples) if sample.get("reference")]
    for group, group_metrics in (
        (list(range(len(samples))), [m for m in metrics if m in REFERENCE_FREE]),
        (with_reference, [m for m in metrics if m not in REFERENCE_FREE]),
    ):
        if not group or not group_metrics:
            continue
        dataset = EvaluationDataset(
            samples=[
                SingleTurnSample(
                    user_input=samples[i]["user_input"],
                    response=samples[i]["response"],
                    retrieved_contexts=samples[i]["retrieved_contexts"],
                    reference=samples[i].get("reference"),
                )
                for i in group
            ]
        )
        result = evaluate(
            dataset,
            metrics=[available[m] for m in group_metrics],
            llm=llm,
            embeddings=embeddings,
            run_config=run_config,
            raise_exceptions=True,  # un trabajo fallido aborta la puntuación: no se convierte en NaN silencioso
            show_progress=False,
            **counting,
        )
        if usage is not None:
            tokens = result.total_tokens()
            usage["input_tokens"] = usage.get("input_tokens", 0) + tokens.input_tokens
            usage["output_tokens"] = usage.get("output_tokens", 0) + tokens.output_tokens
            usage["evaluations"] = usage.get("evaluations", 0) + 1
        frame = result.to_pandas()
        for position, index in enumerate(group):
            for metric in group_metrics:
                rows[index][metric] = _number(frame[metric].iloc[position])
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Puntúa muestras de generación con RAGAS.")
    parser.add_argument("samples", type=Path, help="JSON con la lista de muestras.")
    parser.add_argument("--out", type=Path, default=None, help="Dónde escribir las puntuaciones (JSON).")
    parser.add_argument("--metrics", nargs="+", default=list(METRICS), choices=METRICS)
    parser.add_argument(
        "--usage-out", type=Path, default=None, help="Escribe los tokens que la API reportó al puntuar (JSON)."
    )
    args = parser.parse_args(argv)

    if not has_real_key():
        print("ERROR: hace falta una OPENAI_API_KEY real (el juez de RAGAS es un LLM).", file=sys.stderr)
        return 2
    raw = args.samples.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()  # hash del archivo REALMENTE consumido: ata el resultado a sus muestras
    samples = json.loads(raw.decode("utf-8"))
    usage: dict | None = {} if args.usage_out else None
    rows = score_samples(samples, args.metrics, usage)
    payload = [
        {"id": sample.get("id"), "scores": row, "samples_artifact_sha256": digest}
        for sample, row in zip(samples, rows, strict=True)
    ]
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.usage_out:
        args.usage_out.write_text(
            json.dumps(
                {"judge_model": JUDGE_MODEL, "samples": len(samples), "samples_artifact_sha256": digest, **usage},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"Puntuaciones de {len(payload)} muestras escritas en {args.out}.")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
