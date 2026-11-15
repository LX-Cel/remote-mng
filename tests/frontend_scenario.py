"""Run the local DOM harness and await its final scenario promise."""
import subprocess


_RUNNER = """
(async () => {
    const source = require('node:fs').readFileSync(0, 'utf8');
    const scenario = require('node:vm').runInThisContext(source, {filename: 'frontend-scenario.cjs'});
    if (!scenario || typeof scenario.then !== 'function') {
        throw new Error('The final expression must be the async scenario promise');
    }
    await scenario;
    console.log('RMG_FRONTEND_COMPLETED');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def run_scenario(node, source, *, timeout=20):
    completed = subprocess.run(
        [node, "-e", _RUNNER], input=source, capture_output=True, text=True,
        encoding="utf-8", timeout=timeout,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "RMG_FRONTEND_COMPLETED" in completed.stdout.splitlines(), (
        "Async scenario did not finish; a pending promise may have been abandoned"
    )
