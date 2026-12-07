# Pixelz AI Tools

Connect the **Pixelz Platform** and **Pixelz Automation** APIs directly to your AI coding assistant. This monorepo provides integrations for **Claude Code**, **OpenAI Codex**, **GitHub Copilot**, **Cursor**, **Antigravity**, **Windsurf / Devin Desktop**, and **OpenCode** — plus a universal `.agents/skills` target — enabling automated image retouching workflows with zero-context security.

---

## Prerequisites

| Requirement | Version | Check |
|-------------|---------|-------|
| Node.js | v24.11 or higher | `node --version` |
| pnpm | v11 or higher — only for the Node.js MCP track | `pnpm --version` |
| Python | v3.12 or higher | `python --version` |
| Python `venv` module | Included with Python; Debian/Ubuntu need `sudo apt install python3-venv` | `python -m venv --help` |

You only need Node.js **or** Python depending on your language choice during installation — not both. The Node.js CLI tools use only Node's built-ins (`fetch`, `process.loadEnvFile`), so the Node.js Skills track installs no packages at all.

The Python track never touches your system Python: the installer creates a virtual environment, installs `pip==26.2.1` into it (so the 7-day release quarantine is enforced whatever pip your system ships), and installs the pinned dependencies there. This also works on Homebrew/Debian/Ubuntu Pythons that refuse global installs (PEP 668).

---

## The Two Integration Tracks

This toolkit offers two paths for integration. During installation, you choose **one**:

### Track 1: MCP Servers (Native Tooling)

For AI agents that support the **Model Context Protocol (MCP)**. Exposes Pixelz endpoints as native tools the AI can call directly. Includes automatic local file handling, full parameter support, input validation before anything is sent, tool annotations (read-only / destructive hints), and real-time execution. Available in both **Node.js (TypeScript)** and **Python**.

Both servers implement the **2026-07-28** MCP specification (stateless core, `server/discover`,
cacheable list results) via MCP SDK v2 — `@modelcontextprotocol/server` 2.4.0 on Node.js and
`mcp` 2.3.0 on Python. Clients still speaking a 2025-era revision are served unchanged through
the legacy `initialize` handshake, so older agent CLIs keep working without any config change.

### Track 2: AI Agent Skills (High-Reliability Instructions)

For agents that use the **Agent Skills** standard (`SKILL.md`). Provides 22 procedural skill packages that give the AI deep knowledge of how to use Pixelz services. Uses the CLI tools (`cli.js`/`cli.py`) as internal execution engines. Available in both **Node.js** and **Python**.

The installer rewrites each skill's command to the **absolute** path of the CLI it installed, so skills work from any working directory — not just the repo root.

---

## Key Features

### Zero-Context Auth Guard
AI agents never see or handle your raw API keys. All tools load credentials internally from a `.env` file. If keys are missing or rejected, the tools return a structured `[AUTH_ERROR]` guiding the user to configure their environment — and the MCP servers tell the agent never to ask for a key in the chat.

### Transparent Local File Uploads
Provide a local file path (e.g., `/home/user/product.jpg`) or a public URL. The tools automatically detect local paths and perform a secure, multi-step S3 upload (presigned URL + binary PUT) internally. To the AI, the process is a single seamless step.

### Agentic Ergonomics
Every skill and tool is optimized for AI reliability:
- **Polling Guidance**: States expected job duration and instructs one check per turn rather than a wall-clock wait an agent cannot honor.
- **Exhaustive Enums**: All possible options provided (e.g., 17 model-crop anatomical locations).
- **Success Criteria**: Guides the AI on how to format output (Markdown tables for invoices, templates, etc.).
- **Outcome-specific next steps (MCP)**: Results are compact JSON with a `next_step` field when the outcome calls for one — check a queued job later, pass a finished trimap on, involve the user when Pixelz needs a reply, fetch the next page. Errors end with a `Next step:` line saying how to recover (fix `.env`, don't guess IDs, retry without `sync`, don't resubmit a billable job blindly).
- **Every parameter described**: Each tool and parameter carries a description, identical in the Node.js and Python servers (the test suite compares them word for word).

---

## Installation

### 1. Clone the Repository

```bash
git clone https://github.com/Pixelz-Inc/pixelz-ai-tools.git
cd pixelz-ai-tools
```

### 2. Run the Interactive Installer

The installer walks you through choosing your language, track, and AI agent. It handles all dependency installation, build steps, and agent registration automatically.

**Windows (PowerShell):**
```powershell
.\scripts\install.ps1
```
If PowerShell refuses to run scripts, use `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1`. Windows PowerShell 5.1 and PowerShell 7 both work.

**Mac/Linux (Bash):**
```bash
chmod +x scripts/install.sh
./scripts/install.sh
```

#### Non-interactive install (scripts, CI, AI agents)

Every prompt can be answered with a flag. Anything you leave out is still asked for; without a terminal the installer exits with an error listing the missing flags instead of waiting.

| Bash | PowerShell | Values |
|------|------------|--------|
| `--lang` | `-Lang` | `node` or `python` |
| `--track` | `-Track` | `mcp` or `skills` |
| `--agent` | `-Agent` | `claude`, `codex`, `copilot`, `cursor`, `antigravity`, `windsurf`, `opencode`, `universal` (`universal`: skills only) |
| `--scope` | `-Scope` | `global` or `local` |
| `--target` | `-Target` | project folder for `local` (implies `local` when the scope is omitted) |

```powershell
.\scripts\install.ps1 -Lang python -Track skills -Agent claude -Scope local -Target C:\Projects\my-shop
```
```bash
./scripts/install.sh --lang python --track skills --agent claude --scope local --target ~/projects/my-shop
```

Run `./scripts/install.sh --help` for the same list.

### 3. Configure Credentials

The installer creates a `.env` file from the included template and prints its location. Open it and fill in your API keys:

- **Global install**: `pixelz-ai-tools/.env` (the repository root).
- **Local install**: `<your project>/.pixelz/.env`.

You only need keys for the API(s) you intend to use (Platform, Automation, or both). If a value contains `#`, wrap it in double quotes (`KEY="abc#123"`): unquoted, Node.js reads `#` as the start of a comment.

### What the Installer Does

1. Prompts you to choose a **language** (Node.js or Python), **track** (MCP or Skills), **AI agent**, and **install scope** (global or local).
2. Installs dependencies and builds servers (MCP track), or deploys the 22 skills (Skills track — the Python CLI's packages are pip-installed into a virtual environment; the Node.js CLI needs none). The virtual environment is `.venv` in the repository for a global install, or `.pixelz/venv` in your project for a local one; the MCP servers and the skills are registered with that environment's interpreter by absolute path.
3. Creates the `.env` file from the template.
4. **Registers everything with your agent** — no manual config editing. MCP servers are added to the agent's own config file (or via `claude mcp add` for Claude Code). Your existing settings and servers are kept, your original file is saved next to it as `<file>.pixelz-backup` the first time the installer changes it (reinstalling never overwrites that backup), and a file the installer cannot safely rewrite (for example JSON with comments, or a file that is not UTF-8) is left untouched with the entries printed for you to paste.

**Local installs** put everything they add to your project — the CLI tools, the shared module they load (`.pixelz/shared/`), the `.env` and, for Python, the virtual environment — in a single `.pixelz/` folder. Your own `package.json`, lockfile and `requirements.txt` are never touched, and `.pixelz/` ignores itself in git so the `.env` cannot be committed by accident.

**Versions and updates:** every install prints the Pixelz AI Tools version (the `version` in `package.json`), and a local install records it in `.pixelz/VERSION`. To update, `git pull` and run the installer again with the same choices; when the stamped version differs it prints `Updating Pixelz tools in <target> from X to Y` and replaces the copied CLI tools. Your `.env` is kept.

### Supported Agents

| Agent | Skills (global · local) | MCP servers (global · local) |
|---|---|---|
| Claude Code | `~/.claude/skills` · `.claude/skills` | `claude mcp add --scope user` · `.mcp.json` |
| OpenAI Codex | `~/.agents/skills` · `.agents/skills` | `~/.codex/config.toml` · `.codex/config.toml` ¹ |
| GitHub Copilot (CLI and VS Code) | `~/.copilot/skills` · `.github/skills` | `~/.copilot/mcp-config.json` · `.github/mcp.json` ¹ |
| Cursor | `~/.cursor/skills` · `.cursor/skills` | `~/.cursor/mcp.json` · `.cursor/mcp.json` |
| Antigravity (formerly Gemini CLI) | `~/.gemini/antigravity-cli/skills` · `.agents/skills` | `~/.gemini/config/mcp_config.json` · `.agents/mcp_config.json` |
| Windsurf / Devin Desktop | `~/.codeium/windsurf/skills` · `.windsurf/skills` | `~/.config/devin/mcp_config.json` (Windows: `%APPDATA%\devin\mcp_config.json`) ² |
| OpenCode | `~/.config/opencode/skills` · `.opencode/skills` | `~/.config/opencode/opencode.json` · `opencode.json` |
| Universal (skills only) | `~/.agents/skills` · `.agents/skills` — read by Codex, Copilot, Cursor, OpenCode and Windsurf | — |

Codex and the Universal target use the same `.agents/skills` folder (Antigravity too, for a local install), so uninstalling for one removes the Pixelz skills for the others as well; the uninstaller says so when it happens.

`~` is your home folder (`%USERPROFILE%` on Windows). ¹ The agent loads project-level servers only after you mark the project as trusted. ² Windsurf has no project-level MCP config, so a local install registers the servers for your user account (pointing at the project's `.env`).

**Gemini CLI users:** Google moved individual users from Gemini CLI to Antigravity CLI on 2026-06-18, so the installer now targets Antigravity. Uninstalling for Antigravity also removes Pixelz entries an earlier version of this installer added to Gemini CLI.

---

## Project Structure

```
pixelz-ai-tools/
├── mcp-servers/          # Track 1: MCP server integrations (Node.js & Python)
│   ├── platform/         #   Platform API server
│   └── automation/       #   Automation API server
├── skills/               # Track 2: 22 AI Agent Skill packages (SKILL.md)
├── cli-tools/            # CLI utilities supporting the Skills track (Node.js & Python)
│   ├── platform/         #   Platform API CLI
│   └── automation/       #   Automation API CLI
├── shared/               # Code both tracks load: HTTP, redaction, logging, validation (Node.js & Python)
├── scripts/              # Installers and uninstallers (interactive, or driven by flags)
│   ├── agents.json       #   Where each AI agent reads skills and MCP config
│   └── agent-config.mjs  #   Registers/unregisters with agents (Python twin: agent_config.py)
├── tests/                # Test suite
│   ├── node/             #   Vitest tests for Node.js components
│   └── python/           #   pytest tests for Python components
├── .env.example          # Credential template
└── .github/workflows/    # CI: build and test on every push/PR
```

---

## Testing

```bash
# One-time setup: the Node suite spawns the CLIs (both languages), imports the servers and compares the Node and Python tool lists
(cd mcp-servers/platform/node && pnpm install && pnpm run build)
(cd mcp-servers/automation/node && pnpm install && pnpm run build)
# --uploaded-prior-to P7D (the 7-day quarantine) needs pip 26.1+; pip 26.0 takes an absolute date instead
python -m pip install --uploaded-prior-to P7D -r requirements.txt -r tests/python/requirements.txt \
  -r mcp-servers/platform/python/requirements.txt -r mcp-servers/automation/python/requirements.txt

# Node.js (includes the cross-language CLI and installer tests)
cd tests/node && pnpm install && pnpm exec vitest run

# Python
python -m pytest tests/python/ -v
```

**Linters:**
```bash
ruff check .                                              # Python (correctness rules)
cd tests/node && pnpm exec tsc -p tsconfig.clitools.json  # CLI tools (type-check)
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for full development setup, and [CHANGELOG.md](CHANGELOG.md) for what changed between versions.

---

## Uninstallation

```bash
./scripts/uninstall.sh    # Mac/Linux
.\scripts\uninstall.ps1   # Windows
```

The uninstaller removes only what Pixelz added: the two `pixelz-*` MCP servers from the agent's config, the 22 Pixelz skill folders (your other skills stay), and — for a local install — the project's `.pixelz/` folder (including its Python virtual environment), unless another agent in the same project still uses it. It also cleans up locations that earlier versions of the installer used. A global install's `.venv` in the repository is not deleted; remove it yourself if you no longer use the Python track.

It takes flags too, so it can be scripted:

```powershell
.\scripts\uninstall.ps1 -Agent claude -Scope local -Target C:\Projects\my-shop
```
```bash
./scripts/uninstall.sh --agent claude --scope local --target ~/projects/my-shop
```

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for build instructions, testing, and project conventions.

---

## License

[MIT](LICENSE)
