<div align="center">
  <img src="assets/logo.png" alt="S.I.G.E.R. CAD Logo" width="140" />
  <h1>S.I.G.E.R. CAD</h1>
  <p>
    <strong>AI-Powered SOLIDWORKS Design Assistant &amp; MCP Orchestration Platform</strong>
  </p>
  <p>
    Created by <strong>Syarif Hidayatullah</strong> — Institut Teknologi Sumatera (ITERA)
  </p>
  <p>
    Integrates a multi-provider AI orchestrator, a typed SOLIDWORKS MCP engine, and a native SOLIDWORKS WebView2 Task Pane add-in to automate 3D CAD modeling, assemblies, drawings, exports, and engineering workflows.
  </p>
</div>

---

## Overview

**S.I.G.E.R. CAD** bridges modern Large Language Models (LLMs) with a live **SOLIDWORKS** session through the **Model Context Protocol (MCP)**. Instead of generating brittle macros blindly, the AI orchestrator inspects geometry, executes typed COM API calls through a dedicated STA dispatcher, verifies feature rebuilds, and streams real-time progress and viewport previews directly inside SOLIDWORKS.

### Key Capabilities

- **Native SOLIDWORKS Task Pane Add-in (`sw-addin`)**: Embeds the Web UI inside SOLIDWORKS via Microsoft WebView2 and automatically manages the local backend lifecycle.
- **Multi-Provider AI Orchestrator (`ai-orchestrator`)**: FastAPI + SSE streaming backend supporting 9Router (local gateway), DeepSeek, SandBase, OpenRouter, and Gemini with automatic failover and key rotation.
- **Typed SOLIDWORKS MCP Engine (`cad-engine`)**: C# MCP server driving the SOLIDWORKS COM API with compile-time type safety, automatic rollback on failed features, geometric entity resolution, and live viewport screenshots.
- **Local-First Security**: Binds strictly to `127.0.0.1`, enforces browser origin checks, and keeps API keys isolated in `.env`.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    SOLIDWORKS Desktop                       │
│  ┌───────────────────────────────────────────────────────┐  │
│  │  sw-addin (C# .NET 4.8 + WebView2 Task Pane)          │  │
│  └──────────────────────────┬────────────────────────────┘  │
└─────────────────────────────┼───────────────────────────────┘
                              │ HTTP / SSE (127.0.0.1:8765)
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  ai-orchestrator (Python FastAPI + SSE + Multi-LLM Router)  │
└─────────────────────────────┬───────────────────────────────┘
                              │ MCP (stdio)
                              ▼
┌─────────────────────────────────────────────────────────────┐
│  cad-engine (C# SOLIDWORKS MCP Server / Typed COM API)      │
└─────────────────────────────┬───────────────────────────────┘
                              │ COM (STA Thread)
                              ▼
                  Live SOLIDWORKS Session
```

---

## Repository Structure

| Directory | Stack | Description |
|---|---|---|
| [`ai-orchestrator/`](ai-orchestrator/) | Python, FastAPI, SSE, MCP | AI agent loop, prompt engineering, multi-provider LLM failover, session storage, and Web UI (`ui/`). |
| [`cad-engine/`](cad-engine/) | C# (.NET) | SOLIDWORKS MCP server (`SolidWorksMcp.slnx`) with unit tests, live tests, and API documentation. |
| [`sw-addin/`](sw-addin/) | C# (.NET Framework 4.8, x64) | SOLIDWORKS COM Add-in (`SigerCadAddin.csproj`), WebView2 task pane host, and PowerShell registration scripts. |
| [`assets/`](assets/) | PNG / WebP | Project branding and logo assets. |

---

## Prerequisites

- **OS**: Windows 10 / 11 (x64)
- **CAD**: SOLIDWORKS installed (with `SOLIDWORKS\api\redist` interop assemblies)
- **Python**: Python 3.10+
- **.NET**: .NET SDK (for `cad-engine`) &amp; .NET Framework 4.8 Developer Pack (for `sw-addin`)
- **Runtime**: Microsoft Edge WebView2 Runtime

---

## Getting Started

### 1. Configure Environment Variables

Copy the example environment file and add your API keys:

```powershell
cd ai-orchestrator
Copy-Item .env.example .env
```

Edit `ai-orchestrator/.env` and configure at least one provider (e.g., `NINEROUTER_API_KEY`, `DEEPSEEK_API_KEY`, or `SANDBASE_API_KEY`).

> **Note:** Never commit `.env` to version control. It is excluded by `.gitignore`.

### 2. Set Up the AI Orchestrator

```powershell
cd ai-orchestrator
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Build the CAD Engine &amp; SOLIDWORKS Add-in

Build the MCP server:

```powershell
cd cad-engine
dotnet build SolidWorksMcp.slnx -c Release
```

Build the SOLIDWORKS Task Pane Add-in (pass `-p:SolidWorksApiDir=...` if SOLIDWORKS is installed in a custom path):

```powershell
cd ..\sw-addin
dotnet build SigerCadAddin.csproj -c Release
```

### 4. Register the SOLIDWORKS Add-in (Optional)

Run PowerShell **as Administrator** to register the COM add-in with SOLIDWORKS:

```powershell
cd sw-addin
.\register.ps1
```

To unregister later:

```powershell
.\unregister.ps1
```

### 5. Run Standalone Server (Without Add-in)

You can also start the orchestrator directly and open the Web UI in your browser:

```powershell
.\ai-orchestrator\.venv\Scripts\python.exe .\ai-orchestrator\server.py
```

Then navigate to `http://127.0.0.1:8765`.

---

## Testing

Run the Python orchestrator &amp; SSE parser tests:

```powershell
.\ai-orchestrator\.venv\Scripts\python.exe .\ai-orchestrator\test_sse_parser.py
.\ai-orchestrator\.venv\Scripts\python.exe -m unittest .\ai-orchestrator\test_orchestrator_optimizations.py
```

Run the C# unit tests for `cad-engine`:

```powershell
dotnet test .\cad-engine\tests\SolidWorksMcp.UnitTests\SolidWorksMcp.UnitTests.csproj
```

---

## Security &amp; Safety Notes

- **Loopback Isolation**: The FastAPI server binds to `127.0.0.1:8765` and rejects cross-origin browser requests outside `localhost:8765` / `127.0.0.1:8765`.
- **Credential Hygiene**: API keys, local session histories (`ai-orchestrator/data/`), and screenshot caches (`ai-orchestrator/.cache/`) are ignored by `.gitignore`.
- **Live CAD Precaution**: Always save open SOLIDWORKS documents before running autonomous agent workflows. Refer to [`cad-engine/README.md`](cad-engine/README.md) and [`cad-engine/SECURITY.md`](cad-engine/SECURITY.md) for detailed CAD safety policies.

---

## Creator

- **Syarif Hidayatullah** — Institut Teknologi Sumatera (ITERA)

---

## Attribution &amp; Disclaimer

- The `cad-engine/` component builds upon [`solidworks-mcp`](https://github.com/soheil-mp/solidworks-mcp). See [`cad-engine/LICENSE`](cad-engine/LICENSE) and [`cad-engine/THIRD-PARTY-NOTICES.md`](cad-engine/THIRD-PARTY-NOTICES.md) for license details.
- **Disclaimer**: This project is unofficial and is not affiliated with, endorsed by, or supported by Dassault Systèmes. SOLIDWORKS is a trademark of Dassault Systèmes SolidWorks Corporation.
