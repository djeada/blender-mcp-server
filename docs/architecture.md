# Blender MCP Server — Architecture

## Overview

The Blender MCP Server enables AI assistants (Claude Desktop, etc.) to control Blender through the **Model Context Protocol (MCP)**. It consists of two components that communicate over a local TCP socket.

## Components

```
┌─────────────────┐      stdio       ┌─────────────────────┐    JSON/TCP     ┌──────────────────┐
│  Claude Desktop  │ ◄──────────────► │  MCP Server (Python) │ ◄────────────► │  Blender Add-on  │
│  (MCP Client)    │                  │  server.py           │  localhost:9876 │  (bpy context)   │
└─────────────────┘                  └─────────────────────┘                 └──────────────────┘
```

### 1. External MCP Server (`src/blender_mcp_server/server.py`)

- Built with the official **MCP Python SDK** (`mcp`)
- Uses **stdio** transport (standard for Claude Desktop)
- Registers tools with proper names, descriptions, and JSON schemas
- On tool invocation: serializes the request as JSON (including the auth token), sends it to the Blender add-on via TCP, and waits for the response with the matching `id`
- Drops the connection after a timeout, cancellation, or malformed response so a late reply can never be read by the next request
- Includes structured logging

`server.py` assembles and re-exports the tools defined in `tools/` by feature.
`app.py` owns the MCP instance and transport helpers. A `BlenderSession` owns one bridge
connection, journal recorder and headless job manager. Reconnecting the socket preserves the session.
Closing the session stops its headless jobs and releases the connection.
`knowledge/` holds the packaged guides and workflows.
`pipeline/` holds [asset projects](pipelines.md): the SQLite registry, the template compiler and the run
manager, with `api.py` as the one entry point for the MCP tools and for `service.py`, the JSON-lines process
behind the add-on's Asset Pipeline panel (`pipeline_panel.py`). It needs no bridge; each build step runs in headless Blender through the add-on's `pipeline.py`.
`capabilities.py` assigns each tool to a capability group and resolves the startup
[profile](profiles.md); `search.py` ranks on-demand matches and `wire.py` bounds compact payloads and
keeps the full copies for continuation reads.
`connection.py` handles authenticated TCP requests and response framing.
`headless.py` manages background Blender processes and jobs. The packaged add-on
provides the shared rendering, export and project commands. Importing the package alone does not
register tools or start the server.

### 2. Blender Add-on (`addon/__init__.py`)

- Standard Blender add-on (register/unregister lifecycle)
- On enable: starts a **TCP socket server** on `localhost:9876` and creates the auth token file if needed
- Listens for JSON command messages from the MCP server; unauthenticated or malformed input closes the connection
- Executes commands in Blender's Python context (`bpy`)
- Returns structured JSON results
- On disable / Blender exit: gracefully shuts down the socket server

The add-on entrypoint contains metadata and exports `register`/`unregister`.
The implementation is split by responsibility:

| Module | Responsibility |
|---|---|
| `runtime.py` | Compose settings, dispatch, script execution, jobs, and server lifecycle |
| `settings.py`, `paths.py`, `auth.py` | Preferences, file-access policy, and token authentication |
| `commands.py` | One command registry defining handlers, validators, undo behavior, and worker-thread eligibility |
| `scene.py`, `project.py`, `objects.py`, `modifiers.py`, `placement.py`, `collections.py`, `mesh.py`, `history.py`, `batch.py` | Scene, file, object and mesh operations |
| `materials.py`, `material_slots.py`, `pbr.py`, `shader_graph.py`, `material_diagnostics.py`, `material_preview.py`, `images.py`, `image_stats.py` | Materials, textures and their checks |
| `camera.py`, `lighting.py`, `lighting_report.py`, `rigs.py`, `world.py`, `color_management.py` | Cameras, lights, lighting rigs, the world and exposure |
| `animation.py`, `capture.py`, `rendering.py`, `importing.py` | Timeline and keyframes, viewport captures, renders, exports and imports |
| `pipeline.py`, `headless_runner.py` | Build steps of asset pipelines and the entry point of background Blender |
| `execution.py`, `script_source.py` | Approved script loading, execution and bounded output capture |
| `job_state.py`, `jobs.py` | Shared job status and history, plus main-thread scheduling and cancellation |
| `transport.py` | TCP framing and the main-thread request queue |
| `ui.py` | Blender preferences, panel, operators, and registration |
| `models.py`, `geometry.py`, `paging.py` | Dependency-free parameter validation, primitive vertex/face data and paged listings |
| `protocol.py`, `policy.py` | The wire contract and the file-access and network policy, shared with the server |

Each runtime owns its mutable settings, job table, and last-execution status.
Feature handlers do not import the UI, transport, or add-on entrypoint. The
transport authorizes and validates each request before dispatch. Successful
mutations record an undo checkpoint when Blender supports it. The transport
enforces a size limit on each newline-delimited request. The queue has a capacity and separate queue and execution deadlines. Scene loads change the generation and fail pending work. See [Policy and recovery](policy.md) for the wire error contract.

### 3. Optional Examples (`examples/`)

Asset generation, scattering, material recipes, and complete demo scenes live
in `examples/library/` and `examples/demos/`. They run through `python.execute`
or directly in Blender, as documented by each script. Core packages never import
examples. Add new scene-specific behavior here using the existing execution API.

### Choosing where behavior belongs

- A tool exposes a reusable operation with a typed contract, such as fitting a light layout to a subject.
- A recipe implements a particular construction or transformation in Blender. Related scripts can
  share a helper under `examples/library/_shared/`. The source loader applies the same path policy
  to both files. The add-on has no dependency on landscape generators or sprite encoders.
- A [workflow](knowledge.md) chooses the stages, guides, suggested arguments and checks for a task.
  For example, the portrait plan recommends a named layout, while the sprite plan combines clip
  checks, fixed-scale rendering and atlas packing. Lighting layouts live in the knowledge library.
  The extension archive also contains that data so existing direct bridge calls can use preset names.
- A [pipeline](pipelines.md) executes a repeatable, versioned build with stored inputs and artifacts.

## Communication Protocol

### Request (MCP Server → Blender Add-on)
```json
{
  "id": "unique-request-id",
  "command": "scene.list_objects",
  "params": {},
  "token": "<contents of ~/.blender-mcp/token>"
}
```

Connection-level rejections (bad token, malformed JSON, oversized request) are
answered with `"id": null` and the connection is closed. `job.status`,
`job.cancel`, and `job.list` are answered on the socket thread so they work while
an async job occupies Blender's main thread; all other commands run on the main
thread through a `bpy.app.timers` queue.

### Response (Blender Add-on → MCP Server)
```json
{
  "id": "unique-request-id",
  "success": true,
  "result": { ... }
}
```

### Error Response
```json
{
  "id": "unique-request-id",
  "success": false,
  "error": "Object 'Cube' not found"
}
```

## Tool Names

Tools are named `blender_<area>_<action>`. [docs/tools.md](tools.md) lists every one with its arguments.

| Prefix | Description |
|---|---|
| `blender_status`, `blender_scene_*`, `blender_project_*` | Bridge state, scene info, object listing, batches, and saving, opening and reverting the file |
| `blender_object_*`, `blender_collection_*`, `blender_mesh_inspect` | Create, transform, parent and delete objects, modifiers, collections, mesh checks |
| `blender_material_*`, `blender_shader_graph_*` | Materials, slots, textures, previews, diagnostics and node graphs |
| `blender_camera_*`, `blender_light_*`, `blender_lighting_*`, `blender_world_*`, `blender_color_management_set` | Cameras, lights, lighting rigs and reports, the world and exposure |
| `blender_timeline_*`, `blender_keyframe_*` | The timeline and transform keyframes |
| `blender_view_capture`, `blender_render_*` | Viewport captures and rendered stills and animations |
| `blender_import_file`, `blender_export_*` | Model import, and export to glTF, OBJ and FBX |
| `blender_history_*` | Undo and redo |
| `blender_python_*`, `blender_job_*` | Python scripts (sync and async) and their jobs |
| `blender_recipe_*`, `blender_guide_*`, `blender_workflow` | The recipe catalog, the offline guides and staged workflows |
| `blender_pipeline_*` | Asset projects, their library and runs |

On the wire the add-on's commands use dotted names such as `scene.list_objects`.

## Python Script Execution

The `python.*` commands let MCP clients execute arbitrary Blender Python code
through the bridge. This is the primary extension point for advanced workflows
that go beyond the predefined tool set.

### Command Flow — `python.execute` (synchronous)

```
MCP Client                MCP Server             Blender Add-on
    │                         │                        │
    │  blender_python_exec    │                        │
    │  {code, args}           │                        │
    │────────────────────────►│                        │
    │                         │  python.execute        │
    │                         │  {code, args, timeout} │
    │                         │───────────────────────►│
    │                         │                        │ validate safety
    │                         │                        │ exec(code, namespace)
    │                         │                        │ capture stdout/stderr
    │                         │                        │◄─── __result__
    │                         │  {success, result,     │
    │                         │   stdout, stderr,      │
    │                         │   duration_seconds}    │
    │                         │◄───────────────────────│
    │  tool response          │                        │
    │◄────────────────────────│                        │
```

### Command Flow — `python.execute_async` (long-running jobs)

```
MCP Client                MCP Server             Blender Add-on
    │                         │                        │
    │  blender_python_exec    │                        │
    │  _async {code}          │                        │
    │────────────────────────►│  python.execute_async  │
    │                         │───────────────────────►│
    │                         │                        │ create job, enqueue
    │                         │  {job_id}              │
    │                         │◄───────────────────────│
    │  {job_id}               │                        │
    │◄────────────────────────│                        │
    │                         │                        │ timer fires → exec
    │  blender_job_status     │                        │
    │  {job_id}               │                        │
    │────────────────────────►│  job.status            │
    │                         │───────────────────────►│
    │                         │  {status:"running"}    │
    │                         │◄───────────────────────│
    │  {status:"running"}     │                        │
    │◄────────────────────────│                        │
    │          ...            │         ...            │ job completes
    │  blender_job_status     │                        │
    │────────────────────────►│  job.status            │
    │                         │───────────────────────►│
    │                         │  {status:"succeeded",  │
    │                         │   result, stdout,      │
    │                         │   stderr}              │
    │                         │◄───────────────────────│
    │  final result           │                        │
    │◄────────────────────────│                        │
```

### Job Lifecycle State Machine

```
                ┌──────────┐
       create ──►  queued  │
                └────┬─────┘
                     │ timer fires
                ┌────▼─────┐
                │ running  ├──── cancel ──► cancelled
                └────┬─────┘
                     │
              ┌──────┴──────┐
              │             │
         ┌────▼────┐  ┌────▼────┐
         │succeeded│  │ failed  │
         └─────────┘  └─────────┘
```

### Safety Model

Script execution runs with a pragmatic local trust model:

0. **Authentication** — only clients that can read the token file (or know
   `BLENDER_MCP_TOKEN`) can reach the bridge at all.
1. **Script path restriction** — `script_path` must be under an explicitly
   configured project root (add-on preference `approved_script_roots`).
   Symlinks are resolved before checking.
2. **Inline code toggle** — `allow_inline_code` preference (default: on). When
   off, only file-based execution is allowed.
3. **Module blocklist** — A lightweight import hook blocks `subprocess`,
   `socket`, `ctypes`, and a few other modules. It is trivially bypassed (for
   example via `os` or `importlib`) and exists only to catch accidents.
4. **Timeout** — Per-request cooperative timeout (default 30s sync, 300s async).
   The timeout and cancellation exceptions derive from `BaseException`, so a
   script's `except Exception:` cannot swallow them. They are checked between
   Python lines and cannot interrupt a long C call such as a bake.
5. **Safe Mode** — disables inline code and restricts render/export/texture
   paths to the approved roots.
6. **Output bounding** — stdout/stderr are capped at 50 KB to prevent
   memory exhaustion.

This is not a sandbox. It is an explicit, auditable policy suitable for local
desktop automation. See `docs/python-execute-design.md` for the full design.

### Execution Logging & Audit Trail

Every script execution is logged with:

- **Request ID** — unique identifier (`exec-<uuid4>` for sync, `job-<uuid4>`
  for async)
- **Source** — `inline` or the script file path (truncated in logs)
- **Duration** — wall-clock seconds
- **Status** — `ok`, `error`, `succeeded`, `failed`, `cancelled`
- **Error summary** — exception type and failing script line, without the message the caller receives

The add-on's UI panel shows the last execution status, making it visible inside
Blender for debugging.

## Lifecycle

1. User enables the Blender add-on → TCP server starts on `localhost:9876`
2. User starts the MCP server (via Claude Desktop config or manually)
3. MCP client sends tool calls → MCP server forwards to Blender → Blender executes → result flows back
4. On shutdown: MCP server closes TCP connection, Blender add-on stops TCP server

## Configuration

### Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "blender": {
      "command": "uvx",
      "args": ["blender-mcp-server"]
    }
  }
}
```
