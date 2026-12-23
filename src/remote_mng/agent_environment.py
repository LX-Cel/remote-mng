"""Build a fresh process environment for a trusted local Agent, never for a remote device."""
from __future__ import annotations

import re

from .runtime import external_environment

# A CLI may rely on arbitrary exported runtime settings. Keep those, while
# separating login credentials, daemon state, injection hooks and shell internals.
_PRIVATE = re.compile(
    r"password|passwd|passphrase|secret|token|credential|authorization|cookie|private|"
    r"access.?key|api.?key|client.?key|auth.?key|connection_string|"
    r"(^|_)(key|auth|pwd|pass|bearer|session|signature|dsn|pat|jwt|sas)(_|$)",
    re.I,
)
_INTERNAL = (
    "RMG_", "REMOTE_MNG_", "MULTICA_", "PYI_", "_PYI_", "_MEIPASS", "PYINSTALLER_",
    "LD_", "DYLD_", "BASH_FUNC_", "BASH_ENV", "GIT_CONFIG_", "GIT_SSH", "SSH_", "GPG_",
    "BASHOPTS", "SHELLOPTS", "HISTFILE", "PROMPT_COMMAND", "BASH_XTRACEFD", "GIT_ASKPASS",
)
_UNSAFE = {
    "_", "PWD", "OLDPWD", "SHLVL", "ENV", "ZDOTDIR", "FPATH", "MODULE_PATH", "CDPATH",
    "PS0", "PS1", "PS2", "PS3", "PS4", "NODE_OPTIONS", "NODE_REPL_EXTERNAL_MODULE",
    "RUBYOPT", "PERL5OPT", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS",
    "GCONV_PATH", "BASH_LOADABLES_PATH", "ZSH_EXECUTION_STRING", "KUBECONFIG",
}
_PROVIDERS = ("CLAUDE", "ANTHROPIC_", "OPENAI_", "CODEX_", "DEEPSEEK_", "DSH_")
_OWN = {
    "claude": {"CLAUDE_CONFIG_DIR", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
               "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"},
    "codex": {"CODEX_HOME", "OPENAI_API_KEY", "OPENAI_BASE_URL"},
    "dsh": {"DSH_HOME", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"},
}
_RUNTIME = {"PYTHONUTF8", "PYTHONIOENCODING", "PYTHONSAFEPATH"}
_CREDENTIAL_VALUE = re.compile(
    r"://[^\s/]+@|-----BEGIN [^-]*PRIVATE KEY|(?:^|[=\s'\"])(?:bearer |sk-[\w-]{10}|gh[pousr]_|github_pat_)"
    r"|(?:^|[;\s])(?:AccountKey|SharedAccessSignature|Password)=",
    re.I,
)


def contains_credential(value):
    return bool(_CREDENTIAL_VALUE.search(value))


def is_sensitive(name: str) -> bool:
    return bool(_PRIVATE.search(name) or "PROXY" in name.upper())


def reserved(name):
    key = name.upper()
    return (key in _UNSAFE or key.startswith(_INTERNAL)
            or (key.startswith("PYTHON") and key not in _RUNTIME))


def device_variables(config):
    """Collect reference names, including jump/proxy/login steps. Never resolve vault values."""
    blocked = set()
    stack = [config]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in {"password_env", "passphrase_env", "username_env", "send_env"} and isinstance(value, str):
                    blocked.add(value.upper())
                elif isinstance(value, (list, dict)):
                    stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return blocked


def child_environment(profile, source=None, *, protected=()):
    """Apply the same boundary both before shell startup and after collecting exports."""
    source = external_environment() if source is None else source
    own = _OWN.get(profile.get("id"), ()) if profile.get("builtin") else ()
    selected = set(profile.get("env_names", ()))
    env = {}
    for name, value in source.items():
        key = name.upper()
        if key in protected or reserved(key):
            continue
        if name not in selected and key not in own:
            if key.startswith(_PROVIDERS) or _PRIVATE.search(key):
                continue
            if contains_credential(value) and key not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}:
                continue
        env[name] = value
    env.update(TERM="xterm-256color", COLORTERM="truecolor")
    return env
