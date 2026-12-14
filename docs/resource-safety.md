# Render memory and crash safety

A render that needs more memory than the machine has does not fail politely: the operating system stops Blender, and unsaved work goes with it. The tools below measure first, refuse early with numbers, move a saved project to a separate process, and explain what happened when Blender is lost anyway. Nothing here blocks a small render: every check is opt-in or reports only.

## Measure

`blender_status` reports the memory of the live Blender:

| Field | Meaning |
|---|---|
| `memory.rss_mb`, `memory.peak_mb` | Resident memory now, and the most it has reached (macOS reports the peak only) |
| `memory.baseline_mb`, `memory.renders` | Memory when the bridge started, and renders since |
| `memory.available_mb` | What the machine could still give (Linux; absent elsewhere) |
| `memory.gpu` | Per GPU: `name`, `used_mb` and `total_mb` of video memory, and `blender_mb`, what this Blender holds on it when the driver says (compute work such as Cycles on CUDA or OptiX). NVIDIA through `nvidia-smi`, AMD through `/sys` on Linux; absent for anything else |
| `memory.warnings` | Growth of 1.5 GB or more over the baseline after three renders, under 2 GB free, or under 1 GB of video memory free on a GPU |

`blender_scene_query operation="render_memory"` estimates what a render would need on top of that, without changing anything. Optional `resolution` and `engine` ask about a different render than the scene's settings. The result has `triangles`, `instances`, `images`, `volumes`, the three `largest` objects, `parts_mb` (geometry, textures, volumes, buffers), `needed_mb`, `process_mb` and `predicted_peak_mb`.

The figure is rough on purpose: it tells a 2 GB render from a 40 GB one. Geometry is counted from the evaluated scene with each subdivision modifier raised from its viewport level to its render level, which is where renders overrun: a cube at viewport level 1 and render level 4 is 64 times heavier at render time, and the object's `render_factor` says so. Textures count once, as decoded pixels. Volumes are a nominal figure. Buffers follow the resolution, the denoiser and extra passes. Objects hidden from the render are not counted. Video memory is not in Blender's Python API, so the estimate does not include it: `memory.gpu` in the status shows what is free before a GPU render, and `device='cpu'` renders in main memory instead.

## Refuse early

`blender_render_still` and `blender_render_animation` take two optional arguments:

- `memory_budget_mb`: estimate first, and refuse if the predicted peak is over it. Nothing is rendered and nothing is written.
- `transport="auto"`: with no budget, the limit is what the process holds plus 80 percent of the free memory.

A refusal has the code `resource_limit` and says what it found: the parts, what the process already holds, the limit, and the largest object with its subdivision factor. The details carry the whole estimate.

With `transport="auto"` and a render the live Blender cannot fit, a saved and unchanged project is estimated again in a fresh headless process, which holds far less than a Blender that has been open for hours, and rendered there. An unsaved or changed project is never rendered from a stale copy: the refusal asks you to save first. The result of a render that was checked has a `preflight` entry with the figures, and `moved_to: "headless"` when it moved. Without a budget and without `auto`, nothing is estimated and the result is unchanged.

## Render long ranges in a separate process

Use the `render-frames` recipe, headless and in the background, so the open session is never at risk:

```
blender_recipe_run render-frames {"output_dir": "/renders/island", "frame_start": 1, "frame_end": 240, "memory_budget_mb": 12000, "stop_above_mb": 14000} transport="headless" blend_file="/work/island.blend" background=true
```

- Each frame is written under a temporary name and renamed when complete, so a file that exists is a whole frame.
- Frames that already exist are skipped. After a crash, a kill or a cancel, run the same arguments again and it carries on at the first missing frame.
- `blender_job_status` lists the seconds, resident memory and peak of every frame so far under `progress.recent` (the last 50, with a `count`), while it runs and after it ends.
- `blender_job_cancel` asks the recipe to stop between frames, waits up to ten seconds, and only then stops the process. A script that stopped itself returns what it finished.
- `stop_above_mb` stops cleanly after a frame when the process holds more than the limit; `next_frame` says where to carry on. `memory_budget_mb` refuses before the first frame, with the estimate.
- `persistent_data` keeps Cycles scene data between frames: faster, and it holds more memory. `motion_blur`, `engine`, `samples` and `resolution` override the scene for the run and are put back.

Seconds per frame and the memory trend show a leak early: a frame that costs more memory each time will say so in the first dozen records.

## Cap a headless Blender

Set `BLENDER_MCP_HEADLESS_MEMORY_MB` (256 or more) before starting the server, and each headless Blender runs in a systemd user scope with that limit and no swap, so the kernel stops it before the rest of the machine suffers. It needs Linux with `systemd-run`; elsewhere the setting is reported in the server log and no limit applies. A headless Blender that was killed returns an error naming the signal and the limit, not just "exited".

A single call can ask for a limit of its own: `blender_python_exec` with `transport="headless"` takes `max_memory_mb` (256 or more). The smaller of the two applies, so a call can lower the server's limit but never raise it, and asking for one does not cap the calls that follow. Where the limit cannot be applied (not Linux, or no `systemd-run`) the call is refused rather than run unprotected, because a call that asks for a limit is relying on it; the server-wide setting, by contrast, is only logged. The kill message says which limit stopped the script. `blender_recipe_run` has no such argument (tool descriptions are part of what a client holds in context); run a long recipe in a server that has the environment limit set, and `render-frames` stops itself at `stop_above_mb`.

## When Blender is lost

While the add-on runs it keeps a small record next to the token file (`session-<port>.json`): process id, Blender version, open file and when it was last saved, resident memory, renders, and Blender's temporary directory. It is removed when the bridge stops cleanly. If the connection drops, the error from the server says what the record shows: whether the process is still running (busy, not dead), or gone, how much memory it last held (a figure over 4 GB is called out as a likely out-of-memory), the last file with its age, and an autosave that holds newer work (`<pid>_autosave.blend` in the recorded temporary directory). Open the file or the autosave with `blender_project_open`. The record has no scene contents, and only a client on the same machine reads it.

## Limits

- The estimate is a guide. Particle and hair systems, simulations, Geometry Nodes that generate a great deal, and displacement are counted only through what the evaluated mesh shows.
- A background Blender never clears its "changed" flag after a save, so `transport="auto"` refuses to move a project from a background session. A desktop session reports it correctly.
- Windows reports resident and peak memory; macOS reports the peak only and has no free-memory figure here. Video memory is read from `nvidia-smi` (NVIDIA, any system that has it) or `/sys/class/drm` (AMD, Linux), reused for 5 seconds, and left out where neither exists; the figure for `blender_mb` needs a driver that lists compute processes.
