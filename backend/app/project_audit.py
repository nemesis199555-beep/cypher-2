"""Evidence-based, read-only inventory of the running CYPHER project.

This module reports observable facts only. File presence is not treated as proof
that a feature is configured, healthy, or has passed a runtime test. Secret
values and absolute filesystem paths are never returned.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _exists(root: Path, relative: str) -> bool:
    return (root / relative).is_file()


def _python_sources(root: Path) -> list[Path]:
    sources: list[Path] = []
    for base in (root / "backend" / "app", root / "tests"):
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if any(part in {".git", ".venv", "__pycache__"} for part in path.parts):
                continue
            if path.name == "project_audit.py":
                continue
            sources.append(path)
            if len(sources) >= 500:
                return sources
    return sources


def _contains_any(paths: list[Path], needles: tuple[str, ...]) -> bool:
    for path in paths:
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")[:512_000].lower()
        except OSError:
            continue
        if any(needle.lower() in content for needle in needles):
            return True
    return False


def _component(
    component_id: str,
    status: str,
    evidence: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    return {
        "id": component_id,
        "status": status,
        "evidence": evidence or [],
        "note": note,
    }


def build_project_audit(
    *,
    project_root: str | Path | None = None,
    database_path: str | None = None,
    capabilities: set[str] | None = None,
    app: Any | None = None,
) -> dict[str, Any]:
    """Return a sanitized inventory based on this checkout and live process.

    Status meanings:
    - code_present: supporting source/config files were found.
    - configured_candidate: required local configuration signals were found;
      the external provider has not been called as part of this audit.
    - online/offline: derived from the worker heartbeat table.
    - not_detected: no matching evidence was found in the bounded scan.
    - unknown: the audit could not establish the fact.
    """
    root = Path(project_root).resolve() if project_root else Path(__file__).resolve().parents[2]
    granted = set(capabilities or ())
    if capabilities is None:
        granted = {
            item.strip()
            for item in os.getenv("CYPHER_AGENT_CAPABILITIES", "memory.read").split(",")
            if item.strip()
        }

    sources = _python_sources(root)
    components: list[dict[str, Any]] = []

    agent_files = [
        path for path in (
            "backend/app/agent_api.py",
            "backend/app/agent_runtime.py",
            "backend/app/orchestrator.py",
            "backend/app/planner.py",
        ) if _exists(root, path)
    ]
    components.append(_component(
        "agent_orchestration",
        "code_present" if len(agent_files) >= 3 else "unknown",
        agent_files,
        "Source presence does not prove a successful live model call.",
    ))

    memory_files = [
        path for path in (
            "backend/app/memory_store.py",
            "backend/app/memory_api.py",
            "backend/app/conversation_store.py",
        ) if _exists(root, path)
    ]
    components.append(_component(
        "persistent_memory",
        "code_present" if memory_files else "not_detected",
        memory_files,
        "Encryption key validity and successful read/write are not tested by this inventory.",
    ))

    worker_files = [
        path for path in (
            "backend/app/worker_main.py",
            "backend/app/worker.py",
            "backend/app/job_queue.py",
            "backend/app/worker_health.py",
        ) if _exists(root, path)
    ]
    worker_status = "unknown"
    worker_summary: dict[str, Any] = {
        "status": "unknown",
        "online_count": 0,
        "jobs_succeeded": 0,
        "jobs_failed": 0,
    }
    if database_path:
        try:
            from .worker_health import WorkerHealthStore

            snapshot = WorkerHealthStore(database_path).snapshot()
            workers = snapshot.get("workers", [])
            worker_summary = {
                "status": snapshot.get("status", "unknown"),
                "online_count": sum(1 for item in workers if item.get("online")),
                "jobs_succeeded": sum(int(item.get("jobs_succeeded", 0)) for item in workers),
                "jobs_failed": sum(int(item.get("jobs_failed", 0)) for item in workers),
            }
            worker_status = worker_summary["status"]
        except Exception:
            worker_status = "unknown"
    components.append(_component(
        "background_worker",
        worker_status if worker_files else "not_detected",
        worker_files,
        "Worker code presence and current heartbeat are reported separately.",
    ))

    test_files_present = (root / "tests").is_dir()
    ci_file = ".github/workflows/tests.yml"
    ci_present = _exists(root, ci_file)
    components.append(_component(
        "automated_tests_and_ci",
        "code_present" if test_files_present and ci_present else "partial_or_not_detected",
        (["tests/"] if test_files_present else []) + ([ci_file] if ci_present else []),
        "This proves test/CI definitions exist, not that the latest workflow passed.",
    ))

    research_file = "backend/app/research_tool.py"
    tavily_key_present = bool(os.getenv("TAVILY_API_KEY", "").strip())
    web_capability_granted = "web.search" in granted
    if _exists(root, research_file):
        research_status = (
            "configured_candidate"
            if tavily_key_present and web_capability_granted
            else "code_present"
        )
    else:
        research_status = "not_detected"
    components.append(_component(
        "web_research",
        research_status,
        [research_file] if _exists(root, research_file) else [],
        "A configured candidate is not proof of provider availability; no search request is made.",
    ))

    pubmed_found = _contains_any(
        sources,
        ("pubmed.ncbi.nlm.nih.gov", "eutils.ncbi.nlm.nih.gov", "europepmc.org"),
    )
    components.append(_component(
        "pubmed_integration",
        "code_present" if pubmed_found else "not_detected",
        [],
        "Bounded scan of backend/app and tests Python sources; no external request was made.",
    ))

    fact_db_files = [
        path for path in (
            "backend/app/fact_db.py",
            "backend/app/fact_store.py",
            "backend/app/facts.py",
            "data/fact_db.json",
            "data/fact_db.sqlite3",
            "data/facts.sqlite3",
        ) if _exists(root, path)
    ]
    components.append(_component(
        "fact_database",
        "code_present" if fact_db_files else "not_detected",
        fact_db_files,
        "Only known conventional module and data paths are checked; a generic database is not assumed to be a Fact-DB.",
    ))

    dataset_files = [
        path for path in (
            "test_dataset.json",
            "data/test_dataset.json",
            "tests/test_dataset.json",
            "tests/fixtures/test_dataset.json",
        ) if _exists(root, path)
    ]
    components.append(_component(
        "reference_test_dataset",
        "code_present" if dataset_files else "not_detected",
        dataset_files,
        "A test suite alone is not evidence of a labeled reference dataset.",
    ))

    rouge_present = _contains_any(sources, ("rouge_score", "calculate_rouge_l", "rouge-l"))
    components.append(_component(
        "rouge_evaluation",
        "code_present" if rouge_present else "not_detected",
        [],
        "No score is calculated during this audit.",
    ))

    metrics_present = _contains_any(
        sources,
        ("log_response_time", "log_memory_usage", "metrics_logger"),
    )
    components.append(_component(
        "runtime_metrics",
        "code_present" if metrics_present else "not_detected",
        [],
        "Source-marker detection only; this audit does not measure latency or RAM.",
    ))

    container_files = [
        path for path in ("Dockerfile", "docker-compose.yml", "railway.json", "railway.toml")
        if _exists(root, path)
    ]
    components.append(_component(
        "deployment_definitions",
        "code_present" if container_files else "not_detected",
        container_files,
        "Deployment definitions do not prove a live deployment or successful release.",
    ))

    provider_ids = [
        item.strip().upper()
        for item in os.getenv("CYPHER_MODEL_PROVIDERS", "").split(",")
        if item.strip()
    ]
    model_providers = []
    for provider_id in provider_ids:
        prefix = f"CYPHER_MODEL_{provider_id}_"
        key_env = os.getenv(prefix + "API_KEY_ENV", "").strip()
        model_providers.append({
            "provider": provider_id.lower(),
            "model_configured": bool(os.getenv(prefix + "NAME", "").strip()),
            "capabilities": sorted({
                item.strip().lower()
                for item in os.getenv(prefix + "CAPABILITIES", "").split(",")
                if item.strip()
            }),
            "credential_env_configured": bool(key_env),
            "credential_present": bool(os.getenv(key_env, "").strip()) if key_env else False,
            "base_url_configured": bool(os.getenv(prefix + "BASE_URL", "").strip()),
        })
    revision = next(
        (
            os.getenv(name, "").strip()
            for name in ("RAILWAY_GIT_COMMIT_SHA", "GITHUB_SHA", "SOURCE_VERSION")
            if os.getenv(name, "").strip()
        ),
        None,
    )

    routes: list[dict[str, Any]] = []
    if app is not None:
        for route in getattr(app, "routes", []):
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if isinstance(path, str) and isinstance(methods, set):
                routes.append({"path": path, "methods": sorted(methods - {"HEAD", "OPTIONS"})})

    return {
        "schema_version": 1,
        "audit_type": "read_only_evidence_inventory",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": "CYPHER",
        "source_revision": revision or "unknown",
        "runtime": {
            "api_process": "running" if app is not None else "not_assessed",
            "database_path_configured": bool(database_path),
            "model_provider_configuration_declared": bool(provider_ids),
            "declared_model_provider_count": len(provider_ids),
            "model_providers": model_providers,
            "tavily_key_present": tavily_key_present,
            "granted_capabilities": sorted(granted),
        },
        "worker": worker_summary,
        "components": components,
        "api_routes": routes,
        "safety": {
            "read_only": True,
            "external_requests_made": False,
            "secret_values_returned": False,
            "absolute_paths_returned": False,
        },
        "interpretation": (
            "File presence is evidence of implementation only. Configuration, "
            "provider reachability, runtime health, and successful tests are separate facts."
        ),
    }
