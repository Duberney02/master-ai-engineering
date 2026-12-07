#!/usr/bin/env python3
"""Behavioural test of the REAL launcher `verification/verify-ragas-s11.sh s12-agent-debug` (Session 12, task 10.2).

It runs the actual shell script with a fake `docker` first in PATH. The fake records every invocation (arguments and
whether the credential variable was present, never its value) and answers the few read-only questions the launcher asks.
It never creates a container and never reaches a provider, so nothing can be billed. What it proves: the arguments,
environment, mounts and networks the billable container would receive, and every refusal that must happen BEFORE a
container is created.

    python3 verification/s12_launcher_test.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "verification" / "verify-ragas-s11.sh"
PROJECT = "verify-s11launchtest"
RUN = "launcher-test"
KEY = "sk-proj-FakeLauncherKey0123456789abcdefABCDEF"
CARRY = "stage-10A-ledger.reconciled.json"
RERANKER = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"

FAKE_DOCKER = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    import json, os, sys
    argv = sys.argv[1:]
    log = os.environ["FAKE_DOCKER_LOG"]
    entry = {"argv": argv, "credential_variable_present": bool(os.environ.get("OPENAI_API_KEY"))}
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\\n")
    cmd = argv[0] if argv else ""
    if cmd == "volume" and argv[1:2] == ["inspect"]:
        sys.exit(1 if os.environ.get("FAKE_NO_VOLUME") else 0)
    if cmd == "network" and argv[1:2] == ["inspect"]:
        # No network exists, unless FAKE_FOREIGN_NET (every name exists WITHOUT the harness label) or FAKE_OWNED_NET=<driver>
        # (every name exists WITH the label of this project, the expected topology and that driver).
        owned = os.environ.get("FAKE_OWNED_NET")
        if not owned and not os.environ.get("FAKE_FOREIGN_NET"):
            sys.exit(1)
        if "-f" in argv:
            fmt, name = argv[argv.index("-f") + 1], argv[-1]
            if "Labels" in fmt:
                print(os.environ["PROJECT"] if owned else "")
            elif "Internal" in fmt:
                print("true" if name.endswith("-int") else "false")
            elif "Driver" in fmt:
                print(owned or "bridge")
        sys.exit(0)
    if cmd == "inspect":
        fmt, name = argv[2], argv[3]
        if "State.Running" in fmt:
            db = name.endswith("-api-db-1")
            print("true" if db and not os.environ.get("FAKE_DB_DOWN") else "false")
        elif "ExitCode" in fmt:
            print("0")
        sys.exit(0)
    if cmd == "exec":
        query = argv[-1]
        if "vector_dims" in query:
            print(os.environ.get("FAKE_CORPUS", "52|15|1536|1536"))
        elif "document_type" in query:
            print(os.environ.get("FAKE_FOREIGN", "0"))
        sys.exit(0)
    sys.exit(0)
    '''
)


def ledger_body(*, charge_102: float = 0.0) -> dict:
    return {
        "stage": "10A",
        "reference": "S12-10A-OWNER-2026-12-01",
        "cap_usd": 0.65,
        "activities": {
            "10.1": {"budget_usd": 0.10, "conservative_charge_usd": 0.00958},
            "1.4": {"budget_usd": 0.05, "conservative_charge_usd": 0.00039042},
            "10.2": {"budget_usd": 0.50, "conservative_charge_usd": charge_102},
        },
    }


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s12-launcher-"))
        (self.tmp / "bin").mkdir()
        fake = self.tmp / "bin" / "docker"
        fake.write_text(FAKE_DOCKER, encoding="utf-8")
        fake.chmod(0o755)
        self.log = self.tmp / "docker.log"
        self.auth = self.tmp / "authorization.json"
        self.auth.write_text('{"authorization_reference": "S12-10A-OWNER-2026-12-01"}', encoding="utf-8")
        self.key_dir = ROOT / ".verification" / "launcher-test"
        self.key_dir.mkdir(parents=True, exist_ok=True)
        self.key_file = self.key_dir / "key.env"
        self.key_file.write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
        self.evidence = ROOT / ".verification" / "evidence" / PROJECT
        shutil.rmtree(self.evidence, ignore_errors=True)
        self.rundir = self.evidence / RUN
        self.rundir.mkdir(parents=True)
        self.write_carry(ledger_body())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.key_dir, ignore_errors=True)
        shutil.rmtree(self.evidence, ignore_errors=True)

    def write_carry(self, body: dict, name: str = CARRY):
        (self.rundir / name).write_text(json.dumps(body), encoding="utf-8")

    def launch(self, step="s12-agent-debug", **extra_env):
        env = {
            "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
            "HOME": os.environ.get("HOME", "/tmp"),
            "MODE": "real",
            "PROJECT": PROJECT,
            "RUN": RUN,
            "S12_AUTH_FILE": str(self.auth),
            "S12_DATA_CONTEXT": "academic",
            "S12_AUTH_REFERENCE": "S12-10A-OWNER-2026-12-01",
            "S12_REAL_EVALUATION": "I_ACKNOWLEDGE_BILLABLE_CALLS",
            "S12_KEY_FILE": str(self.key_file),
            "EVAL_SEND_TEMPERATURE": "false",
            "FAKE_DOCKER_LOG": str(self.log),
        }
        env.update({k: v for k, v in extra_env.items() if v is not None})
        for k in [k for k, v in extra_env.items() if v is None]:
            env.pop(k, None)
        done = subprocess.run(
            ["bash", str(LAUNCHER), step], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120
        )
        calls = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []
        return done, calls

    @staticmethod
    def creates(calls):
        return [c for c in calls if c["argv"][:1] == ["create"]]

    def assert_refused_before_any_container(self, done, calls, needle):
        output = done.stdout + done.stderr  # the launcher merges stderr into its log stream
        self.assertEqual(done.returncode, 2, output)
        self.assertIn(needle, output)
        self.assertEqual(self.creates(calls), [], "a container was created despite the refusal")
        self.assertNotIn(KEY, done.stdout + done.stderr + json.dumps(calls))

    # --- the effective command ------------------------------------------------------------------------------------

    def test_the_agent_debug_container_gets_the_hybrid_configuration_and_the_carried_ledger(self):
        done, calls = self.launch()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        created = self.creates(calls)
        self.assertEqual(len(created), 1)
        argv = created[0]["argv"]
        # the script and its arguments: it RESUMES the reconciled cumulative ledger, in the isolated evidence directory
        script = argv[argv.index("scripts/run_s12_campaign.py") :]
        self.assertEqual(script[:8], ["scripts/run_s12_campaign.py", "run", "--mode", "real", "--stage", "10A", "--activity", "10.2"])
        self.assertIn("--carry-ledger", script)
        self.assertEqual(script[script.index("--carry-ledger") + 1], f"/evidence/{CARRY}")
        self.assertEqual(script[script.index("--out") + 1], "/evidence/s12-10.2")
        self.assertEqual(script[script.index("--authorization") + 1], "/auth/authorization.json")
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "python")
        # configuration: hybrid + the authorized cross-encoder, offline weights, the authorized parameters
        envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        for expected in (
            "RETRIEVAL_SEARCH_MODE=hybrid",
            "RERANKER_ENABLED=true",
            f"RERANKER_MODEL={RERANKER}",
            "AGENT_SEARCH_TOP_K=5",
            "AGENT_SEARCH_DISTANCE_THRESHOLD=0.6",
            "HF_HOME=/hf",
            "HF_HUB_OFFLINE=1",
            "TRANSFORMERS_OFFLINE=1",
            "LLM_SEND_TEMPERATURE=false",
            "AGENT_REASONING_EFFORT=medium",
            "AGENT_MODEL=gpt-5-mini",
            "COMPLEXITY_CLASSIFIER_MODEL=gpt-5-mini",
            "AGENT_MAX_COST_USD=0.25",
            "ADAPTIVE_STATEFUL_DATA_CONTEXT=academic",
            "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE=S12-10A-OWNER-2026-12-01",
            "EMBEDDING_MODEL=text-embedding-3-small",
        ):
            self.assertIn(expected, envs)
        self.assertIn("OPENAI_API_KEY", envs)  # by name only: Docker takes the value from the environment
        self.assertFalse([e for e in envs if e.startswith(("OPENAI_BASE_URL", "REDIS_URL", "OPENAI_API_KEY="))])
        self.assertTrue(created[0]["credential_variable_present"])
        # mounts: exactly the authorized ones, none operational
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        self.assertEqual(len(mounts), 6, mounts)
        self.assertIn(f"{ROOT}/estimador-cag:/app:ro", mounts)
        self.assertIn("/dev/null:/app/.env:ro", mounts)
        self.assertIn(f"{self.rundir}:/evidence", mounts)
        self.assertIn(f"{self.auth}:/auth/authorization.json:ro", mounts)
        self.assertIn(f"{PROJECT}-hfcache:/hf:ro", mounts)
        self.assertEqual(sum(m.endswith("cl100k_base.tiktoken:ro") or "tiktoken-cache" in m for m in mounts), 1)
        allowed_sources = (str(ROOT), PROJECT, str(self.auth), "/dev/null")
        self.assertFalse([m for m in mounts if "docker.sock" in m or not m.startswith(allowed_sources)])
        # networks: the isolated internal one plus the egress one of this project
        self.assertEqual(argv[argv.index("--network") + 1], f"{PROJECT}-int")
        connects = [c["argv"] for c in calls if c["argv"][:2] == ["network", "connect"]]
        self.assertEqual([c[2] for c in connects], [f"{PROJECT}-egress"])
        # both networks are created by the harness with its ownership label and the expected topology
        made = {c["argv"][-1]: c["argv"][2:-1] for c in calls if c["argv"][:2] == ["network", "create"]}
        self.assertEqual(made[f"{PROJECT}-int"], ["--label", f"verify.harness={PROJECT}", "--internal"])
        self.assertEqual(made[f"{PROJECT}-egress"], ["--label", f"verify.harness={PROJECT}"])
        # the credential never travels in an argument or in the output
        self.assertNotIn(KEY, done.stdout + done.stderr + json.dumps(calls))

    def test_a_foreign_network_with_the_same_name_is_refused_untouched_before_any_container(self):
        done, calls = self.launch(FAKE_FOREIGN_NET="1")
        self.assert_refused_before_any_container(done, calls, "no pertenece a este arnés")
        self.assertEqual([c for c in calls if c["argv"][:1] == ["network"] and c["argv"][1] != "inspect"], [])

    def test_an_owned_network_with_a_driver_other_than_bridge_is_refused_before_any_container(self):
        done, calls = self.launch(FAKE_OWNED_NET="macvlan")
        self.assert_refused_before_any_container(done, calls, "no usa el driver bridge")
        self.assertEqual([c for c in calls if c["argv"][:1] == ["network"] and c["argv"][1] != "inspect"], [])

    def test_an_owned_bridge_network_is_reused_without_recreating_it(self):
        done, calls = self.launch(FAKE_OWNED_NET="bridge")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual([c for c in calls if c["argv"][:2] == ["network", "create"]], [])
        self.assertEqual(len(self.creates(calls)), 1)

    def test_clean_never_disconnects_or_removes_a_foreign_network_with_the_same_name(self):
        done, calls = self.launch(step="clean", FAKE_FOREIGN_NET="1")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        touched = [c["argv"] for c in calls if c["argv"][:2] in (["network", "disconnect"], ["network", "rm"])]
        self.assertEqual(touched, [])
        self.assertIn(f"red {PROJECT}-int sin la etiqueta verify.harness={PROJECT}: se conserva", done.stdout)

    def test_clean_disconnects_and_removes_only_owned_networks(self):
        done, calls = self.launch(step="clean", FAKE_OWNED_NET="bridge")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        disconnects = [c["argv"][2:] for c in calls if c["argv"][:2] == ["network", "disconnect"]]
        self.assertEqual(disconnects, [[f"{PROJECT}-int", f"{PROJECT}-api-db-1"]])
        removed = {c["argv"][2] for c in calls if c["argv"][:2] == ["network", "rm"]}
        self.assertEqual(removed, {f"{PROJECT}-int", f"{PROJECT}-egress", f"{PROJECT}-egress-sim", f"{PROJECT}_default"})

    def test_a_custom_carried_ledger_name_is_the_one_that_is_passed(self):
        self.write_carry(ledger_body(), "stage-10A-ledger.other.json")
        done, calls = self.launch(S12_CARRY_LEDGER="stage-10A-ledger.other.json")
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = self.creates(calls)[0]["argv"]
        self.assertEqual(argv[argv.index("--carry-ledger") + 1], "/evidence/stage-10A-ledger.other.json")

    # --- refusals before any container --------------------------------------------------------------------------

    def test_a_wrong_temperature_setting_is_refused(self):
        done, calls = self.launch(EVAL_SEND_TEMPERATURE="true")
        self.assert_refused_before_any_container(done, calls, "EVAL_SEND_TEMPERATURE=false")

    def test_a_missing_carried_ledger_is_refused_and_a_path_outside_the_run_directory_too(self):
        (self.rundir / CARRY).unlink()
        done, calls = self.launch()
        self.assert_refused_before_any_container(done, calls, "falta el ledger acumulado")
        done, calls = self.launch(S12_CARRY_LEDGER="../escape.json")
        self.assert_refused_before_any_container(done, calls, "falta el ledger acumulado")

    def test_an_exhausted_activity_budget_is_refused(self):
        self.write_carry(ledger_body(charge_102=0.50))
        done, calls = self.launch()
        self.assert_refused_before_any_container(done, calls, "saldo")

    def test_an_exhausted_stage_cap_is_refused_even_if_the_activity_has_balance(self):
        body = ledger_body()
        body["activities"]["10.1"]["conservative_charge_usd"] = 0.10
        body["activities"]["10.2"]["conservative_charge_usd"] = 0.49
        body["cap_usd"] = 0.65
        body["activities"]["1.4"]["conservative_charge_usd"] = 0.06  # 0.10 + 0.06 + 0.49 = 0.65
        self.write_carry(body)
        done, calls = self.launch()
        self.assert_refused_before_any_container(done, calls, "saldo")

    def test_the_reranker_weights_volume_must_exist_and_are_never_downloaded_here(self):
        done, calls = self.launch(FAKE_NO_VOLUME="1")
        self.assert_refused_before_any_container(done, calls, "hfcache")

    def test_the_isolated_database_must_be_running(self):
        done, calls = self.launch(FAKE_DB_DOWN="1")
        self.assert_refused_before_any_container(done, calls, "no está en ejecución")

    def test_a_corpus_that_is_not_the_original_is_refused(self):
        done, calls = self.launch(FAKE_CORPUS="53|15|1536|1536")
        self.assert_refused_before_any_container(done, calls, "no es el original")
        done, calls = self.launch(FAKE_FOREIGN="2")
        self.assert_refused_before_any_container(done, calls, "ajenos")

    def test_the_authorization_file_must_be_outside_the_repository(self):
        inside = ROOT / ".verification" / "launcher-test" / "authorization.json"
        inside.write_text("{}", encoding="utf-8")
        done, calls = self.launch(S12_AUTH_FILE=str(inside))
        self.assert_refused_before_any_container(done, calls, "no debe estar dentro del repositorio")

    def test_the_real_switch_is_passed_through_as_given_so_the_script_guard_decides(self):
        done, calls = self.launch(S12_REAL_EVALUATION="")
        self.assertEqual(done.returncode, 0, done.stdout)  # the launcher does not open the guard itself
        argv = self.creates(calls)[0]["argv"]
        self.assertIn("S12_REAL_EVALUATION=", [argv[i + 1] for i, a in enumerate(argv) if a == "-e"])


APPROVED_CARRY = "stage-10A-ledger.repriced-approved.json"


class StructuredProbeAndRouterLauncherTest(LauncherTest):
    """Launcher contract of the 10.1 structured probe and of 10.7 (inherits the helpers, not the 10.2 tests)."""

    def setUp(self):
        super().setUp()
        self.write_carry(ledger_body(), APPROVED_CARRY)

    # the inherited 10.2 tests are covered by LauncherTest itself
    for _name in [n for n in dir(LauncherTest) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def test_the_structured_probe_carries_the_approved_ledger_and_forbids_retries(self):
        done, calls = self.launch("s12-structured-probe", EVAL_LLM_RETRIES="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        argv = self.creates(calls)[0]["argv"]
        script = argv[argv.index("scripts/run_s12_campaign.py") :]
        self.assertEqual(script[script.index("--activity") + 1], "10.1")
        self.assertEqual(script[script.index("--probe") + 1], "structured")
        self.assertEqual(script[script.index("--carry-ledger") + 1], f"/evidence/{APPROVED_CARRY}")
        self.assertEqual(script[script.index("--out") + 1], "/evidence/s12-10.1-structured")
        envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertIn("LLM_RETRIES=0", envs)
        self.assertIn("LLM_SEND_TEMPERATURE=false", envs)
        self.assertFalse([e for e in envs if e.startswith("REDIS_URL")])
        self.assertNotIn(KEY, done.stdout + done.stderr + json.dumps(calls))

    def test_the_structured_probe_refuses_retries_temperature_and_a_missing_ledger(self):
        done, calls = self.launch("s12-structured-probe")
        self.assert_refused_before_any_container(done, calls, "EVAL_LLM_RETRIES=0")
        done, calls = self.launch("s12-structured-probe", EVAL_LLM_RETRIES="1")
        self.assert_refused_before_any_container(done, calls, "EVAL_LLM_RETRIES=0")
        done, calls = self.launch("s12-structured-probe", EVAL_LLM_RETRIES="0", EVAL_SEND_TEMPERATURE="true")
        self.assert_refused_before_any_container(done, calls, "EVAL_SEND_TEMPERATURE=false")
        (self.rundir / APPROVED_CARRY).unlink()
        done, calls = self.launch("s12-structured-probe", EVAL_LLM_RETRIES="0")
        self.assert_refused_before_any_container(done, calls, "falta el ledger acumulado")

    def test_the_router_runs_stage_10b_with_an_independent_ledger_and_no_sdk_retries(self):
        done, calls = self.launch(
            "s12-router", EVAL_LLM_RETRIES="0", S12_DATA_CONTEXT="synthetic", S12_AUTH_REFERENCE="S12-10B-OWNER-2026-12-02"
        )
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        argv = self.creates(calls)[0]["argv"]
        script = argv[argv.index("scripts/run_s12_campaign.py") :]
        self.assertEqual(script[script.index("--stage") + 1], "10B")
        self.assertEqual(script[script.index("--activity") + 1], "10.7")
        self.assertNotIn("--carry-ledger", script)
        self.assertEqual(script[script.index("--out") + 1], "/evidence/s12-10.7")
        envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        for expected in ("LLM_RETRIES=0", "LLM_SEND_TEMPERATURE=false", "COMPLEXITY_CLASSIFIER_MODEL=gpt-5-mini"):
            self.assertIn(expected, envs)
        self.assertFalse([e for e in envs if e.startswith("REDIS_URL")])

    def test_the_router_refuses_retries_temperature_other_models_and_a_carried_ledger(self):
        done, calls = self.launch("s12-router")
        self.assert_refused_before_any_container(done, calls, "EVAL_LLM_RETRIES=0")
        done, calls = self.launch("s12-router", EVAL_LLM_RETRIES="0", EVAL_SEND_TEMPERATURE="true")
        self.assert_refused_before_any_container(done, calls, "EVAL_SEND_TEMPERATURE=false")
        done, calls = self.launch("s12-router", EVAL_LLM_RETRIES="0", S12_CLASSIFIER_MODEL="gpt-5")
        self.assert_refused_before_any_container(done, calls, "solo admite gpt-5-mini")
        done, calls = self.launch("s12-router", EVAL_LLM_RETRIES="0", S12_EXTRA_ARGS="--carry-ledger /evidence/x.json")
        self.assert_refused_before_any_container(done, calls, "S12_EXTRA_ARGS")


class AcademicFinalLauncherTest(LauncherTest):
    """Launcher contract of the single academic run (stage ACADEMIC, activity 10.3)."""

    for _name in [n for n in dir(LauncherTest) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def go(self, **extra):
        env = {"EVAL_LLM_RETRIES": "0", "S12_AUTH_REFERENCE": "S12-ACADEMIC-FINAL-OWNER-2026-12-03"}
        return self.launch("s12-academic-final", **(env | extra))

    def test_one_gpt5_medium_run_with_its_own_ledger_and_the_hybrid_configuration(self):
        done, calls = self.go()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        argv = self.creates(calls)[0]["argv"]
        script = argv[argv.index("scripts/run_s12_campaign.py") :]
        self.assertEqual(script[script.index("--stage") + 1], "ACADEMIC")
        self.assertEqual(script[script.index("--activity") + 1], "10.3")
        self.assertNotIn("--carry-ledger", script)
        self.assertEqual(script[script.index("--out") + 1], "/evidence/s12-10.3-academic")
        envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        for expected in (
            "AGENT_MODEL=gpt-5", "AGENT_REASONING_EFFORT=medium", "COMPLEXITY_CLASSIFIER_MODEL=gpt-5-mini",
            "LLM_RETRIES=0", "LLM_SEND_TEMPERATURE=false", "RETRIEVAL_SEARCH_MODE=hybrid", "RERANKER_ENABLED=true",
            "AGENT_MAX_COST_USD=0.40",
        ):
            self.assertIn(expected, envs)
        self.assertFalse([e for e in envs if e.startswith("REDIS_URL")])
        self.assertNotIn(KEY, done.stdout + done.stderr + json.dumps(calls))

    def test_refusals_before_any_container(self):
        done, calls = self.go(EVAL_LLM_RETRIES="1")
        self.assert_refused_before_any_container(done, calls, "EVAL_LLM_RETRIES=0")
        done, calls = self.go(EVAL_SEND_TEMPERATURE="true")
        self.assert_refused_before_any_container(done, calls, "EVAL_SEND_TEMPERATURE=false")
        done, calls = self.go(S12_EXTRA_ARGS="--carry-ledger /evidence/x.json")
        self.assert_refused_before_any_container(done, calls, "S12_EXTRA_ARGS")
        done, calls = self.go(FAKE_CORPUS="53|15|1536|1536")
        self.assert_refused_before_any_container(done, calls, "no es el original")
        done, calls = self.go(FAKE_DB_DOWN="1")
        self.assert_refused_before_any_container(done, calls, "no está en ejecución")

    def test_the_run_is_never_repeated(self):
        (self.rundir / "s12-10.3-academic").mkdir()
        done, calls = self.go()
        self.assert_refused_before_any_container(done, calls, "no se repite")


if __name__ == "__main__":
    sys.exit(unittest.main(verbosity=2, exit=True) or 0)
