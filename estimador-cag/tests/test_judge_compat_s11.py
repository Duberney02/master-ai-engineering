"""Juez RAGAS compatible con modelos que rechazan `temperature` (Sesión 11, gpt-6-luna).

RAGAS reasigna `llm.temperature` (1e-8) en CADA llamada, así que no basta con construir `ChatOpenAI` sin temperatura: se
inspecciona el cuerpo FINAL que sale del cliente, sobre un transporte HTTP simulado, por las vías sincrónica y asíncrona y a
través de `PydanticPrompt` (la entrada común de las cuatro métricas). Cada escenario corre en un subproceso: importar `ragas`
aquí rompería la comprobación de que el puntuador no lo importa hasta puntuar. Sin red ni claves reales.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROGRAM = r"""
import asyncio, json, sys
import httpx
sys.path.insert(0, "scripts")
import score_ragas_s11 as s

sent = []
def handler(request):
    body = json.loads(request.content)
    sent.append(body)
    text = '{"answer": "ok"}'
    return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 1, "model": body["model"],
        "choices": [{"index": i, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
                    for i in range(body.get("n", 1))],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})

llm = s.build_judge_llm("gpt-6-luna",
    http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

from langchain_core.prompt_values import StringPromptValue
from pydantic import BaseModel
from ragas.llms import LangchainLLMWrapper
from ragas.prompt import PydanticPrompt

class In(BaseModel):
    q: str
class Out(BaseModel):
    answer: str
class P(PydanticPrompt[In, Out]):
    instruction = "Answer."
    input_model = In
    output_model = Out

wrapper = LangchainLLMWrapper(llm)
prompt = StringPromptValue(text="hola")
asyncio.run(wrapper.agenerate_text(prompt, n=1))      # vía asíncrona
wrapper.generate_text(prompt, n=1)                    # vía sincrónica
asyncio.run(wrapper.agenerate_text(prompt, n=3))      # n>1 (answer_relevancy)
parsed = asyncio.run(P().generate(llm=wrapper, data=In(q="a")))   # entrada común de las métricas
from ragas.metrics import answer_relevancy, context_precision, context_recall, faithfulness
print(json.dumps({"class": type(llm).__name__, "parsed": parsed.answer,
                  "metrics": [m.name for m in (faithfulness, answer_relevancy, context_precision, context_recall)],
                  "bodies": [{"temperature": b.get("temperature", "ausente"), "reasoning_effort": b.get("reasoning_effort", "ausente"),
                              "model": b["model"], "n": b.get("n", 1)} for b in sent]}))
"""


def run(program: str, **env) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith("RAGAS_")}
    base.update({"OPENAI_API_KEY": "sk-test-dummy", "RAGAS_DO_NOT_TRACK": "true", "PYTHONDONTWRITEBYTECODE": "1"})
    return subprocess.run([sys.executable, "-I", "-c", program], cwd=ROOT, env={**base, **env}, capture_output=True, text=True, timeout=180)


def payloads(**env) -> dict:
    result = run(PROGRAM, **env)
    assert result.returncode == 0, result.stderr[-1500:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_without_the_compatibility_options_the_judge_behaves_as_before():
    out = payloads()

    assert out["class"] == "ChatOpenAI"  # el mismo cliente de antes, sin subclase
    # RAGAS fija la temperatura en CADA llamada: 1e-8 con n=1 y 0,3 con n>1 (answer_relevancy usa n=3).
    assert len(out["bodies"]) == 4
    assert {b["temperature"] for b in out["bodies"] if b["n"] == 1} == {1e-8}
    assert {b["temperature"] for b in out["bodies"] if b["n"] == 3} == {0.3}
    assert {b["reasoning_effort"] for b in out["bodies"]} == {"ausente"}


def test_the_judge_omits_temperature_even_though_ragas_reassigns_it():
    out = payloads(RAGAS_SEND_TEMPERATURE="false")

    assert out["class"] == "ChatOpenAIWithoutTemperature"
    assert len(out["bodies"]) == 4  # asíncrona, sincrónica, n=3 y PydanticPrompt
    assert {b["temperature"] for b in out["bodies"]} == {"ausente"}
    assert {b["reasoning_effort"] for b in out["bodies"]} == {"ausente"}  # sin definir: no se envía
    assert out["parsed"] == "ok"  # el parsing de la salida estructurada se conserva


def test_the_final_judge_payload_carries_the_configured_reasoning_effort():
    out = payloads(RAGAS_SEND_TEMPERATURE="false", RAGAS_REASONING_EFFORT="none")

    assert {b["temperature"] for b in out["bodies"]} == {"ausente"}
    assert {b["reasoning_effort"] for b in out["bodies"]} == {"none"}
    assert {b["model"] for b in out["bodies"]} == {"gpt-6-luna"} and {b["n"] for b in out["bodies"]} == {1, 3}


def test_the_four_original_metrics_remain_available():
    assert payloads(RAGAS_SEND_TEMPERATURE="false")["metrics"] == [
        "faithfulness", "answer_relevancy", "context_precision", "context_recall",
    ]


def test_an_invalid_reasoning_effort_is_rejected_before_any_request():
    result = run("import sys; sys.path.insert(0, 'scripts'); import score_ragas_s11 as s; s.judge_options()", RAGAS_REASONING_EFFORT="turbo")

    assert result.returncode != 0 and "RAGAS_REASONING_EFFORT inválido" in result.stderr


def test_score_samples_builds_its_judge_through_the_compatible_factory():
    program = r"""
import sys
sys.path.insert(0, "scripts")
import score_ragas_s11 as s
class Reached(Exception): pass
def fake(*a, **k): raise Reached
s.build_judge_llm = fake
try:
    s.score_samples([{"id": "G1", "user_input": "a", "response": "b", "retrieved_contexts": ["c"], "reference": "d"}])
except Reached:
    print("usa-build_judge_llm")
"""
    result = run(program)

    assert "usa-build_judge_llm" in result.stdout, result.stderr[-800:]


def test_the_run_config_and_the_sdk_retries_are_unchanged():
    sys.path.insert(0, str(ROOT / "scripts"))
    import score_ragas_s11 as scorer

    assert scorer.RAGAS_RUN_CONFIG == {"max_workers": 2, "max_retries": 2, "timeout": 120} and scorer.SDK_MAX_RETRIES == 0


def test_the_judge_options_default_to_the_previous_behaviour(monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import score_ragas_s11 as scorer

    monkeypatch.delenv("RAGAS_SEND_TEMPERATURE", raising=False)
    monkeypatch.delenv("RAGAS_REASONING_EFFORT", raising=False)
    assert scorer.judge_options() == {"send_temperature": True, "reasoning_effort": None}
    monkeypatch.setenv("RAGAS_SEND_TEMPERATURE", "False")
    monkeypatch.setenv("RAGAS_REASONING_EFFORT", "")
    assert scorer.judge_options() == {"send_temperature": False, "reasoning_effort": None}
