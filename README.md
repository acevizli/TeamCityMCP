# TeamCity MCP Server

A local MCP server that exposes your TeamCity CI/CD pipeline to Claude Code in VS Code.

---

## Setup

### 1. Install dependencies

```bash
cd /Users/kobil/TCMCP
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Set your TC token

Never commit this. Export it in your shell profile (`~/.zshrc` / `~/.bashrc`):

```bash
export TC_ACCESS_TOKEN="your-teamcity-bearer-token"
```

### 3. Add `.tc-config.json` to each project

Copy the template into your project root:

```bash
cp /Users/kobil/TCMCP/.tc-config.json.template /path/to/your-project/.tc-config.json
```

Edit it:

```json
{
  "tc_url": "https://teamcity.dev.kobil.com",
  "project_id": "MyTeam_MyProject",
  "default_branch": "main"
}
```

The `project_id` is the TeamCity project ID — visible in the TC URL:  
`https://teamcity.dev.kobil.com/project/MyTeam_MyProject`

### 4. Register the MCP server in VS Code

Add to your VS Code `settings.json` (or `.vscode/mcp.json`):

```json
{
  "mcpServers": {
    "teamcity": {
      "command": "/Users/kobil/TCMCP/.venv/bin/python",
      "args": [
        "/Users/kobil/TCMCP/server.py",
        "--project-dir",
        "${workspaceFolder}"
      ],
      "env": {
        "TC_ACCESS_TOKEN": "${env:TC_ACCESS_TOKEN}"
      }
    }
  }
}
```

---

## Available tools

| Tool | What it does |
|------|-------------|
| `tc_get_config` | Show current TC config (URL, project ID, branch) |
| `tc_get_project` | Project metadata, sub-projects, build configs |
| `tc_get_subprojects` | List direct sub-projects |
| `tc_get_build_types` | List all build configurations and their IDs |
| `tc_get_branches` | Branches that have builds in the project |
| `tc_get_builds` | Query builds (filter by branch, status, count) |
| `tc_get_latest_build` | Single most-recent build on a branch |
| `tc_get_build_detail` | Full build metadata by ID |
| `tc_get_build_log` | Full plain-text build log (can be large) |
| `tc_get_build_log_tail` | Last N lines of the log (default 200) |
| `tc_get_build_problems` | Structured failure reasons from TC |
| `tc_get_build_test_failures` | Failed test list with details |
| `tc_get_build_statistics` | Duration, queue time, artifact size, etc. |
| `tc_diagnose_failure` | **One-shot diagnosis**: problems + test failures + log tail |

---

## Typical Claude workflow

```
You:    "My push on feature/login-fix broke the pipeline. Diagnose it."

Claude: 1. tc_get_latest_build(branch="feature/login-fix")
           → build ID 123456, status FAILURE
        2. tc_diagnose_failure(build_id=123456)
           → problems, test failures, last 300 log lines
        3. Explains root cause and suggests a fix
```

---

## Project layout

```
TCMCP/
├── server.py               # MCP server entry point
├── tc_client.py            # TeamCity REST API client
├── tc_config.py            # Per-project config loader
├── pyproject.toml          # Python package / dependencies
├── .tc-config.json.template  # Copy to your project and fill in
└── vscode-mcp-settings.json  # Paste into VS Code settings
```
