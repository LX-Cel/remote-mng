"""The Node process can exit successfully with an unresolved promise."""
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for frontend scenarios")


def test_scenario_must_finish_its_async_assertions():
    run_scenario(NODE, "new Promise(resolve => setImmediate(resolve));")
    with pytest.raises(AssertionError, match="Async scenario did not finish"):
        run_scenario(NODE, "(async () => { await new Promise(() => {}); throw Error('unreached'); })();")
    with pytest.raises(AssertionError, match="failed assertion"):
        run_scenario(NODE, "(async () => { await Promise.resolve(); throw Error('failed assertion'); })();")
    with pytest.raises(AssertionError, match="final expression"):
        run_scenario(NODE, "void 0;")
