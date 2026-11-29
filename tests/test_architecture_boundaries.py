"""Structural checks for dependency directions already established by the migrations."""
from pathlib import Path
import runpy


def test_runtime_import_cycles_have_named_owners():
    script = Path(__file__).resolve().parents[1] / "scripts" / "architecture_graph.py"
    architecture = runpy.run_path(str(script))
    graph = architecture["import_graph"]()
    # Existing deferred cycles are recorded in docs/architecture-governance.md.
    pending = {
        ("remote_mng.command_install", "remote_mng.distribution"),
        ("remote_mng.transfer_batch", "remote_mng.transports"),
    }
    assert set(architecture["cycles"](graph)) <= pending
    assert {name for name, deps in graph.items() if "remote_mng.core" in deps} == {"remote_mng.daemon"}
    assert "remote_mng.administration" not in graph["remote_mng.target_lifecycle"]
    assert "remote_mng.inspection_runs" not in graph["remote_mng.diagnostics"]
    assert "remote_mng.console_http" not in graph["remote_mng.session_collaboration"]
