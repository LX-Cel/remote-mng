"""Required release resources and the files each local console may serve."""

CONSOLE_ASSETS = {
    "index.html": "text/html",
    **{name: "application/javascript" for name in (
        "app.js", "extensions.js", "help.js", "motion.js", "settings-draft.js", "console.js", "terminal-text.js", "log-page.js",
        "terminal-kit.js", "terminal-editor.js", "terminal-inspector.js", "terminal-panes.js", "terminal-stamps.js",
        "terminal-workspace.js",
        "agent-cli.js", "agent-runs.js", "xterm.js", "xterm-fit.js", "terminal-stream.js", "direct-terminal.js",
        "testing.js", "workflows.js",
        "workflow-editor.js", "workflow-log.js", "workflow-places.js", "workflow-editor-checklist.js",
        "workflow-templates.js", "workflow-environments.js", "task-home.js", "task-locations.js",
        "files.js", "monitor.js", "environment.js", "inspections.js", "device-list.js", "password-receipts.js",
        "device-groups.js", "device-packages.js", "device-activities.js", "work-views.js", "workbench.js",
    )},
    **{name: "text/css" for name in (
        "extensions.css", "agent-cli.css", "style.css", "xterm.css", "console-views.css", "workflow-checklist.css",
        "workflow-templates.css", "workflow-environments.css", "task-home.css",
        "device-workspace.css", "work-views.css", "workbench.css", "terminal-workspace.css",
    )},
}
UPDATE_DOCUMENT = "update.html"
UPDATE_ASSETS = {
    UPDATE_DOCUMENT: "text/html",
    "update.js": "application/javascript",
    "motion.js": CONSOLE_ASSETS["motion.js"],
    "style.css": CONSOLE_ASSETS["style.css"],
}

# The license is shipped with xterm and is not a public console route.
RUNTIME_RESOURCES = (
    *(f"dashboard/{name}" for name in dict.fromkeys((*CONSOLE_ASSETS, *UPDATE_ASSETS, "xterm-LICENSE"))),
    "job-helper-v1.sh", "job-storage-v1.sh", "helper-runtime-v1.sh", "monitor-v1.sh",
    "claude_skill/remote-mng/SKILL.md", "claude_skill/remote-mng/scripts/rmg.sh",
    "claude_skill/remote-mng/scripts/prepare.sh",
    *(f"claude_skill/remote-mng/scripts/skill-{name}.sh" for name in ("update", "files", "release")),
    *(f"claude_skill/remote-mng/references/{name}.md" for name in (
        "execution", "interactive", "jobs", "monitoring", "recovery", "shell",
        "targets", "tasks", "testing", "updates", "workflows", "skill-updates", "boards", "agents",
    )),
)
