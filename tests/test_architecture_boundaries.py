"""Structural checks for dependency directions already established by the migrations."""
from pathlib import Path
import runpy


def test_runtime_imports_are_acyclic_and_follow_owned_boundaries():
    script = Path(__file__).resolve().parents[1] / "scripts" / "architecture_graph.py"
    architecture = runpy.run_path(str(script))
    graph = architecture["import_graph"]()
    assert architecture["cycles"](graph) == []
    assert {name for name, deps in graph.items() if "remote_mng.core" in deps} == {"remote_mng.daemon"}
    assert "remote_mng.administration" not in graph["remote_mng.target_lifecycle"]
    assert "remote_mng.inspection_runs" not in graph["remote_mng.diagnostics"]
    assert "remote_mng.console_http" not in graph["remote_mng.session_collaboration"]
