# Object Creator v2 — engine ↔ browser API (milestone M1)

Status: spec, v2 branch. First issue 2026-12-03 (API **1.0**); revision 2026-12-07 (API **1.1**, `/api/v1`);
revision 2026-12-07 (API **1.2**, additive: full-resolution as-is, lossless clean "lean", budget 0 = no limit, §19).
Implements: `docs/V2_PLAN.md` M1. Consumers: M2 (server, `objcreator/server/`), M3 (web UI, `objcreator/web/`), M4 (as-is path).

Revision 2026-12-07 (this file is the contract; where M2–M4 code and this text disagree, §18 lists it):

- new setting `use_fill` (bool, default `false`) for the 2D fill (§4.3, §4.4) → API minor bump to `1.1` (§12);
- "open a local path" made an explicit endpoint-level flow, large-file (200 MB+) upload rules spelled out (§6.2);
- the brief's job list "load / fit / asis / plan / build / save / send" mapped onto kinds + `mode` (§6.3, D4);
- as-is build now `build.build_asis` (M4 landed), G1/G2/G8 closed (§16); module layout incl. `objcreator/web/` (§14.2);
- decision log (§17), spec ↔ code drift list (§18).

Hard rules carried in from the plan and `CONTRACT.md`:

- Engine modules stay unchanged: `loaders, colour, simplify, plan2d, gdl, build, archicad, model`.
  Everything new is a thin adapter under `objcreator/server/` (listed in §14).
- No Qt, no VTK, no pyvista in v2. The browser draws 3D (three.js) and 2D (SVG).
- Units: metres, Z-up, bottom-centre origin (X/Y centred, base on z = 0) by default — the engine convention.
- **Send = embed into the library only, never place.** `ArchicadLink.place` is not reachable from this API.
- **Save .gsm is always available**, with or without Archicad running.

---

## 0. Assumptions (stated, not verified with the user)

1. One user, one machine, one browser tab normally. Two tabs work (shared state, both get events) but are not a goal.
2. The server and the browser run on the same machine. Nothing listens on a LAN interface.
3. LP_XMLConverter comes with an **installed** Archicad 30 (`build.find_converter`). "Works without Archicad" means
   *Archicad not running / no Tapir*; compiling a `.gsm` still needs Archicad 30 installed. Without it the build fails
   with `converter_missing` and the UI offers the uncompiled XML (§10.4).
4. The engine is CPU-bound and already uses a process pool (`simplify._run_pool`). Running two heavy jobs at once only
   slows both, so the server runs **one engine job at a time** (one lane, §7.4).
5. Browser targets: current Chrome, Edge, Safari, Firefox. All support `EventSource`, `fetch` streaming upload bodies
   (as a `File`/`Blob`), and three.js `GLTFLoader`.

---

## 1. Decisions at a glance

| Topic | Decision | Why |
|---|---|---|
| Server tech | **stdlib `http.server.ThreadingHTTPServer`** | 0 MB extra, no extra native wheel per OS/arch, enough for 1 user. FastAPI only if WebSockets become necessary (§15). |
| Transport for progress | **One SSE stream** `GET /api/v1/events` for all jobs + Archicad status | Simplest; `EventSource` auto-reconnects; one stream keeps us far from the 6-connections-per-host limit of HTTP/1.1. Commands go over plain `POST`. No WebSocket. |
| Security | bind `127.0.0.1`, random port, random per-launch token, cookie after first open, Host + Origin checks | §3 |
| Job model | `POST /api/v1/jobs {kind}` → `job_id`; kinds `load, fit, plan, build, save, send`; cancel via `POST …/cancel` | Mirrors the Qt worker (`ui/worker.py`) one-to-one. |
| Modes | `asis` and `optimise` (API field `mode`) mapped onto existing `Settings` | §4.2 — `asis` already exists in the engine as the legacy single-level faithful build. |
| Upload | raw-body `PUT` per file into an upload folder (multi-file: .gltf + .bin + textures, .obj + .mtl + images) | No multipart parsing (`cgi` is deprecated and removed in 3.13); folders and drag-drop of several files work. |
| 3D transfer | **GLB** (binary glTF 2.0) per original and per LOD, textures embedded, optional `_deviation_mm` vertex attribute | three.js loads it natively; trimesh 5.2.2 already in the deps writes it (checked: textures + `_deviation_mm` survive export). |
| 2D transfer | **SVG** (for display) + **JSON** (for overlay, dims, snapping) | SVG renders directly; JSON feeds the plan overlay in the 3D Top view. |
| Versioning | URL prefix `/api/v1` + `GET /api/v1/version` + `hello` SSE event with `instance_id` | §12 |

---

## 2. Process, launch, lifetime

### 2.1 Command line (replaces the Qt entry point in `objcreator/__main__.py`, M2)

```
python -m objcreator [FILE] [--port N] [--no-browser] [--workdir DIR] [--max-upload-mb 2048] [--idle-exit-min 10]
python -m objcreator --selftest [FILE]          # headless engine check, unchanged behaviour minus the Qt part
```

- `--port 0` (default) asks the OS for a free port. A fixed port is allowed for debugging.
- After the socket is bound, the server opens `http://127.0.0.1:<port>/?t=<token>` with `webbrowser.open`.
- `FILE` given → the server enqueues a `load` job with `source.path = FILE` before the browser opens, with
  `follow = ["fit", "plan"]`, so the page shows it on arrival.
- `multiprocessing.freeze_support()` stays first in `__main__` (frozen exe + process pool).
- The Tapir launcher (`tapir/ObjectCreator_Tapir.py`) keeps starting `python -m objcreator` with `OC_AC_PORT`; it needs
  no change other than the requirements file.

### 2.2 Single instance

`~/.objcreator/server.json` (`0600` on Mac, user profile ACL on Windows): `{pid, port, token, instance_id, started}`.
A second launch reads it, checks `GET /api/v1/version` on that port with header `X-OC-Token`, and if it answers it
only opens the browser on `http://127.0.0.1:<port>/?t=<token>` and exits. Stale file (no answer) → overwrite.
With `FILE`, the second launch first `POST`s a `load` job (path source) to the running instance.

### 2.3 Shutdown

- `POST /api/v1/shutdown` (UI menu "Quit").
- Auto-exit when no SSE client has been connected for `--idle-exit-min` minutes (default 10) and no job is queued
  or running. A closed tab therefore does not leave a server running forever; a reload reconnects within seconds.
- On exit: cancel jobs, delete the workdir (§5.3), remove `server.json`.

---

## 3. Security (single user, localhost)

1. **Bind** `127.0.0.1` only (never `0.0.0.0`, never `::`). No firewall prompt on Windows/macOS for loopback.
2. **Token**: `secrets.token_urlsafe(32)` per launch, never written to logs.
3. **First open**: `GET /?t=<token>` with a valid token → `303 See Other` to `/` with
   `Set-Cookie: oc_token=<token>; HttpOnly; SameSite=Strict; Path=/` (no `Secure`: plain http on loopback).
   The redirect removes the token from the address bar and history.
4. **Every other request** (static files included, except `/favicon.ico`) needs the cookie **or** header
   `X-OC-Token: <token>` (scripts, tests, the second-instance check). Missing/wrong → `401 unauthorized`.
   `EventSource` and `<a download>` send the cookie automatically (same origin), so the UI never handles the token.
5. **Host check** (DNS-rebinding defence): `Host` must be `127.0.0.1:<port>` or `localhost:<port>`, else
   `421 forbidden_host`.
6. **Origin check** on `POST/PUT/PATCH/DELETE`: if an `Origin` header is present it must be `http://127.0.0.1:<port>`
   or `http://localhost:<port>`, else `403 forbidden_origin`. No CORS headers are ever sent.
7. **Headers on every response**: `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`,
   `Cache-Control: no-store` (API; GLB/SVG get `private, max-age=3600` + `ETag`, they are immutable per id),
   and for HTML:
   `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; connect-src 'self' blob:; script-src 'self'; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:`.
   No CDN at runtime (three.js is bundled in `objcreator/web/`, M3).
8. **Upload paths**: relative paths are normalised; reject absolute paths, drive letters, `..`, NUL, and names longer
   than 255 → `400 bad_path`. Files land only inside the upload folder.
9. **Server-side paths** (`source.path`, save `folder`) are accepted from a token holder because that is the local
   user. They are used as given; the server never deletes anything outside its workdir.

---

## 4. Settings

### 4.1 Wire format

Every job that needs settings carries the **full** settings object (a snapshot). The server fills missing fields with
defaults, validates, and stores the normalised copy in the job. There is no hidden server-side "current settings".

`GET /api/v1/settings/schema` returns, per field: `type, default, enum|min/max/step, unit, label, help, group,
modes, invalidates`. It is generated from `model.Settings` (`dataclasses.fields`) plus a static annotation table in
`server/settings.py`. `POST /api/v1/settings/normalise {settings}` → `{settings, changed:[field], invalidates:[stage]}`
(the UI calls it after the name field loses focus, the same as `_name_edited` in the Qt window).

### 4.2 Modes

| API `mode` | Engine `Settings` | Fit call | Build call | Budget |
|---|---|---|---|---|
| `optimise` (default) | `mode="hybrid", multi_lod=True` | `simplify.fit_lods` | `build.build` → `build_lods` | `budget_mb` is a hard target: Detailed decimated to fit, warnings |
| `asis` | `mode="faithful", multi_lod=False, keep_textures=True` | `simplify.fit_parts_ex` (faithful branch: cleanup only — weld, degenerate faces, parts < `min_part_mm`, enclosed parts) | `build.build_asis(asset, s, progress, cancel, fits=, plan=)` (M4) | never shrinks; `budget_mb` is only the **warning threshold** |

`asis` produces a one-level `.gsm` with `iDetLevel3D` fixed and hidden, textures (PGON{2} frames) and the full baked
plan; it reuses the fit and plan passed in (no refit, no re-bake). If `build_asis` is missing (an older engine), the
adapter falls back to the legacy `build.build` single-level path. In the UI, "Convert (as-is)" and
"Optimise (LOD)" are the two tabs.

### 4.3 Fields

`invalidates`: which cached results become stale when the field changes.
`load` = reload the file (implies everything); `fit`; `plan`; `build` = only the `.gsm` parameters/defaults change.

| API field | Engine field | Type / range (from Qt widgets) | Default | Modes | Invalidates |
|---|---|---|---|---|---|
| `mode` | `mode` + `multi_lod` | `asis` \| `optimise` | `optimise` | – | fit, build |
| `archicad_name` | `archicad_name` **and** `title` | string → `archicad.sanitize_name` (A–Z a–z 0–9 _ -, ≤ 60) | `sanitize_name(<file name>)` | both | build |
| `unit` | `unit` | `auto, mm, cm, m, in, ft` | `auto` | both | load |
| `up_axis` | `up_axis` | `auto, Y, Z` | `auto` | both | load |
| `rotate_z_deg` | `rotate_z_deg` | `0, 90, 180, 270` | `0` | both | load |
| `origin` | `origin` | `bottom_center, min_corner, bottom_back_left` | **`bottom_center`** | both | load |
| `texture_search_dirs` | `texture_search_dirs` | list of server paths | `[]` | both | load |
| `tolerance_mm` | `tolerance_mm` | 0.5 … 60, step 0.5 | `8.0` | optimise | fit |
| `simple_tol_factor` | `simple_tol_factor` | 1.5 … 20, step 0.5 | `4.0` | optimise | fit |
| `budget_mb` | `budget_bytes` (= MB × 1 048 576) | 0 … 1024, step 0.5; **0 or `null` = no limit** (API 1.2) | `2.0` | both (asis: warn only) | fit |
| `lean` (API 1.2) | `lean` | bool: lossless clean (§19.2) + compact GDL text | `false` | both | fit |
| `min_part_mm` | `min_part_mm` | 0 … 200 | `4.0` | both | fit, plan |
| `keep_floor_parts` | `keep_floor_parts` | bool | `true` | both | fit |
| `keep_textures` | `keep_textures` | bool | `true` | optimise (asis forces `true`) | fit |
| `plan_quality` | `plan_quality` | `full, compressed` | `full` | both | plan |
| `plan_res_mm` | `plan_res_mm` | 0.2 … 10 (compressed only) | `1.5` | both | plan |
| `lod_default` | `lod_default` | `0` Auto, `1` Detailed, `2` Medium, `3` Simple | `2` | optimise | build |
| `faithful_2d_sections` | `faithful_2d_sections` | bool | `true` | optimise | build |
| `plan_display` | `plan_display` | `1` Projected (live), `2` Symbolic (baked) | `2` | both | build |
| `show_projection` | `show_projection` | `1` To Floor Plan Range, `2` Entire Element | `2` | both | build |
| `show_edges_2d` | `show_edges_2d` | bool | `true` | both | build |
| `hotspot_bbox` | `hotspot_bbox` | bool | `true` | both | build |
| `smooth_edges_3d` | `smooth_edges_3d` | bool | `true` | both | build |
| `show_edges_3d` | `show_edges_3d` | bool | `false` | both | build |
| `use_fill` (API 1.1) | `use_fill` | bool | **`false`** | both | build |
| `fill_type`, `fill_pen`, `fill_bg_pen` | same | int ≥ 0 (attribute indices); only used when `use_fill` | `1, 1, 0` | both | build |
| `overhead_ltype`, `overhead_pen` | same | int ≥ 1 | `2, 1` | both | build |
| `cut_height_m` | `cut_height_m` | 0 … 10 | `1.0` | both | build |

Not exposed: `out_dir` (server-controlled, §5.3), `subtype_guid` (fixed General GDL Object), `plan_mode`
(dead field: nothing outside `model.py` reads it; `plan_display` replaced it).
The Qt UI exposed: name, unit, up axis, rotate, LOD default, Faithful 2D, tolerance, budget, min part, simple
factor, plan quality, plan display, show projection, 4 checkboxes, material colours. v2 adds `origin` and `mode`.

Fingerprints (server, for reuse): `load_key` = source + load fields; `fit_key` = `load_key` + mode + fit fields;
`plan_key` = `load_key` + plan fields + `min_part_mm`. A build reuses a fit/plan only when its key matches
(this is the Qt `_reusable` rule, made explicit).

### 4.4 `use_fill` (2D fill on/off, API 1.1)

Being added to `model.Settings` on `main` (2026-12-07); reaches v2 by merge. Contract, whatever the engine detail:

- `false` (default): the `.gsm` plan symbol draws outline + inner lines only, no fill polygon. `true`: the plan also
  draws the fill region (`Plan2D.fills`, even-odd) with `fill_type` / `fill_pen` / `fill_bg_pen` — the v1/1.0 behaviour.
  Note the **default changes** from 1.0 (which always filled) to no fill.
- `Plan2D.fills` is always computed by `plan2d.bake_plan` (cheap, part of the outline pass), so `use_fill` invalidates
  `build` only, never `plan`, and is **not** part of `plan_key`. The plan JSON/SVG always carry the fills (§9).
- Preview = output: the SVG plan view and the 3D Top overlay show `g.oc-fill` iff `use_fill` (the "Fill" toggle in the
  plan toolbar starts at the setting's value and changing it edits the setting). The fill-attribute fields are shown
  disabled while `use_fill` is false.
- Adapter rule (`server/settings.py:to_engine`): pass `use_fill` to `Settings(...)` only if the field exists
  (`"use_fill" in {f.name for f in dataclasses.fields(Settings)}`). Until main is merged into v2 the engine ignores it
  and always fills; the schema still lists it. After the merge the check is a no-op. Engine modules stay unedited by v2.
- Whether the engine bakes it as a build-time switch or as a GDL parameter (e.g. `bUseFill`, user-switchable in
  Archicad) is an engine choice; the API is the same in both cases.

---

## 5. Resources and ids

### 5.1 Ids

Opaque strings, prefixed by type: `up_…` upload, `job_…`, `as_…` asset, `fit_…`, `pl_…` plan, `bd_…` build.
Results are **immutable**: a new fit gets a new `fit_id`. That makes GLB/SVG URLs cacheable by id.

### 5.2 What lives where

| Resource | Holds (engine types) | Created by |
|---|---|---|
| upload | folder of uploaded files | `POST /uploads` |
| asset | `model.Asset` (parts, materials), `load_key`, material ids | `load` job |
| fit | `model.LodFits` (optimise) or `list[model.Fit]` (asis), `fit_key`, `asset_id` | `fit` job (or inside `build`) |
| plan | `model.Plan2D`, `plan_key`, `asset_id` | `plan` job (or inside `build`) |
| build | `model.BuildResult` + out folder, `asset_id`, settings | `build` or `send` job |

Retention: the last **3 assets** with their fits/plans/builds stay in memory; older ones are evicted
(`410 gone`, code `evicted`). Uploads are deleted with their asset or after 1 h unused.

### 5.3 Workdir

`--workdir` or `<tempdir>/objcreator_v2_<instance_id>/`:
`uploads/<upload_id>/…`, `assets/<asset_id>/` (passed as `Settings.out_dir` to `loaders.load`, so images extracted
from .3dm/.glb land in `_src_textures` here), `builds/<build_id>/` (passed as `Settings.out_dir` to `build.build`).
Deleted on exit. **Save** copies from `builds/<id>/` to the user's folder; nothing is built straight into it.

### 5.4 Material ids

`simplify.merge_duplicate_materials` runs inside every fit and may merge materials (shrinks `asset.materials` and
re-points parts), and `build._prepare_textures` replaces `MaterialSpec` objects. Indices are therefore not stable.
The server gives each material a stable `mid` (`m0`, `m1`, …):

- right after `loaders.load`, the load job calls `merge_duplicate_materials` once and assigns mids by index;
- after a fit, mids follow object identity (merge keeps the surviving objects); a merged-away mid becomes an
  **alias** of the survivor (`aliases` in the asset JSON);
- after a build, mids follow position (`_prepare_textures` replaces in place, same index).

---

## 6. Endpoints

All JSON bodies are UTF-8 `application/json`. All responses carry `X-OC-Api: 1.0`.

### 6.1 Meta

| Method, path | Purpose |
|---|---|
| `GET /` | Web UI (`objcreator/web/index.html`); `?t=` bootstrap (§3) |
| `GET /static/…` | bundled UI assets (three.js, CSS, JS) |
| `GET /api/v1/version` | `{api:"1.0", app:"2.0.0-dev", instance_id, python, platform, engine:{trimesh, numpy}, supported:[".obj",…]}` (`supported` = `loaders.SUPPORTED`) |
| `GET /api/v1/settings/schema` | §4.1 |
| `POST /api/v1/settings/normalise` | §4.1 |
| `GET /api/v1/prefs`, `PUT /api/v1/prefs` | `{save_folder (default ~/ObjectCreator_out, as v1), theme, last_mode}` in `~/.objcreator/prefs.json` |
| `POST /api/v1/shutdown` | §2.3 → `202` |

### 6.2 Uploads

```
POST /api/v1/uploads                         -> 201 {"upload_id":"up_7f…"}
PUT  /api/v1/uploads/{upload_id}/files/{relpath}
     body = raw file bytes, Content-Length required, Content-Type ignored
                                             -> 201 {"path":"textures/wood.jpg","bytes":123456}
GET  /api/v1/uploads/{upload_id}             -> {"files":[{"path","bytes"}], "main_candidates":["chair.gltf"]}
DELETE /api/v1/uploads/{upload_id}           -> 204
```

- Client sends every dropped file (folder drops keep `webkitRelativePath`), then starts a `load` job naming `main`.
- `main_candidates` = files whose extension is in `loaders.SUPPORTED`, largest first; the UI picks if > 1.
- Unsupported main → `415 unsupported_file`.
- Progress of the upload itself is client-side (`XMLHttpRequest.upload.onprogress`; `fetch` has no upload progress).

**Large files (200 MB+ photogrammetry scans, big .ifc/.3dm)**:

- Never held in memory on either side. Browser: the body is the `File` object itself (the browser streams it from
  disk); no `FileReader`, no `arrayBuffer()`. Server: `Content-Length` is required and checked against
  `--max-upload-mb` (default **2048**) **before** any byte is read → `413 too_large`; then the body is copied from
  `rfile` to the destination file in 1 MiB chunks. A short body (client aborted) deletes the partial file →
  `400 bad_request`. No `Content-Length` (e.g. `Transfer-Encoding: chunked`) → `411 length_required`.
- One file per request, files sent sequentially (one TCP stream saturates loopback; parallel PUTs only add disk seeks).
- Uploads land in the workdir on the temp drive; if free space < `Content-Length` + 10 % → `507 insufficient_storage`
  (`retryable:false`, message says to use "Open local path" instead).
- For anything already on the local disk the **local-path flow below is preferred**: no copy, no doubled disk use,
  no upload time. The UI uses it whenever it knows a path (CLI `FILE`, Tapir launcher, pasted path, OS picker).

### 6.2b Open a local path (localhost only, so allowed)

```
POST /api/v1/os/pick-file   {start?}            -> {"path":"D:\\scans\\chair.obj"} | 204 cancelled | 501 not_supported
POST /api/v1/jobs           {kind:"load", source:{path:"D:\\scans\\chair.obj"}, settings, follow:["fit","plan"]}
```

- `source.path` is read **in place**: absolute path on the server machine (= the user's machine), no copy into the
  workdir. Companion files (`.mtl`, `.bin`, textures) resolve relative to it exactly as when the engine is run from the
  CLI. Missing file → job error `load_failed` (`FileNotFoundError`); unsupported extension → `415` at submit time.
- `pick-file` uses the same native dialogs as `pick-folder` (§6.9) with a filter built from `loaders.SUPPORTED`; on
  `501` the UI shows a text field for a pasted path. The browser's own `<input type=file>` cannot reveal paths, which is
  why this goes through the server.
- Security: only a token holder can call it (§3.9), and it only ever **reads**.

### 6.3 Jobs

```
POST /api/v1/jobs            body {kind, …}  -> 202 {"job_id":"job_…","state":"queued","superseded":["job_…"]}
GET  /api/v1/jobs?active=1                   -> {"jobs":[Job]}
GET  /api/v1/jobs/{job_id}                   -> Job
POST /api/v1/jobs/{job_id}/cancel            -> 202 Job   (idempotent; finished job -> 200 unchanged)
```

`Job`:

```json
{"job_id":"job_3c…","kind":"fit","state":"running","progress":0.42,"message":"clearance",
 "asset_id":"as_1a…","created":"2026-12-03T10:15:02Z","started":"…","ended":null,
 "result":null,"error":null,"warnings":[]}
```

`state`: `queued → running → done | failed | cancelled`. `progress` 0..1 (from the engine callbacks
`progress(fraction, message)`), `message` = the engine's message (`"cleanup"`, `"clearance"`, `"plan"`, `"compile"`, …).

Job bodies and results:

| kind | Body | `result` |
|---|---|---|
| `load` | `{source: {upload_id, main} \| {path}, settings, follow?: ["fit","plan","analyse"]}` (`path` = §6.2b) | Asset summary (§6.4) |
| `analyse` (API 1.2) | `{asset_id, settings}` | LeanReport (§19.3); no mutation. Also cached for `GET …/assets/{id}/lean` |
| `fit` | `{asset_id, settings}` | Fit summary (§6.5) |
| `plan` | `{asset_id, settings}` | Plan summary (§6.6) |
| `build` | `{asset_id, settings, fit_id?, plan_id?}` | Build summary (§6.7) |
| `save` | `{build_id, folder?, overwrite?: false, include_xml?: false}` | `{folder, files:[…], overwritten:[…]}` |
| `send` | `{asset_id, settings, build_id?, on_conflict?: "overwrite"\|"rename"}` | `{build: Build summary, embed: {ok, name, gsm_name, folder:"ObjectCreator", files, reported_error, replaced?}}` |

- **Brief job names → API**: "fit (optimise LOD)" = `kind:"fit"` with `settings.mode:"optimise"`;
  "asis (convert as-is)" = `kind:"fit"` / `"build"` / `"send"` with `settings.mode:"asis"`. There is no `asis` kind:
  the stages (fit → plan → build → save/send), ids, reuse keys, events and cancel rules are identical for both modes;
  only the engine function per stage differs (§4.2, decision D4). A server receiving `kind:"asis"` answers
  `400 bad_request` with `detail.hint = "use kind fit/build with settings.mode=asis"`.
- `follow` enqueues the listed jobs with the same settings when the load is done (the Qt window did load → fit →
  plan the same way). Their ids arrive as `job` events with `parent: <load job_id>`.
- `build` with `fit_id`/`plan_id` reuses them only if their keys match the settings (§4.3); otherwise it fits/bakes
  inside the build (progress covers both) and the result says `reused: {fit: false, plan: true}`.
- `send` with `build_id` whose settings match → embed only. Otherwise build first (0..0.8 progress), then embed
  (0.85 "Embedding…", 1.0) — same split as `MainWindow.send_to_archicad`.
- `save` without `folder` uses `prefs.save_folder`.

### 6.4 Assets

```
GET    /api/v1/assets/{asset_id}                    -> Asset
GET    /api/v1/assets/{asset_id}/original.glb       -> model/gltf-binary (§8)
GET    /api/v1/assets/{asset_id}/lean               -> last LeanReport (§19.3) of this asset; 404 not_found if none yet (API 1.2)
PATCH  /api/v1/assets/{asset_id}/materials/{mid}    body {color?:[r,g,b] sRGB 0..1, transparency?: 0..1}
DELETE /api/v1/assets/{asset_id}                    -> 204   drops asset, fits, plans, builds and their temp files (the web UI "Clear" button cancels the asset's jobs first)
```

`Asset`:

```json
{"asset_id":"as_1a…","source":{"name":"chair.glb","path":"…"},
 "parts":66,"faces":6148,"extents_mm":[640,720,780],
 "detected":{"unit":"m","up":"Y","note":""},
 "scene_warning":false,
 "default_name":"chair",
 "materials":[{"mid":"m0","name":"Fabric","color":[0.42,0.31,0.22],"transparency":0,
               "texture":{"name":"chair_diff.jpg","url":"/api/v1/assets/as_1a…/textures/m0"},
               "source_of_colour":"texture"}],
 "aliases":{"m5":"m2"},
 "materials_rev":3,
 "urls":{"original_glb":"/api/v1/assets/as_1a…/original.glb"}}
```

- `scene_warning` = `faces > 300000 or max extent > 3 m or parts > 100` (Qt `_on_loaded` banner rule).
- `detected.note` = `asset.unit_note` set by `loaders._finalise`.
- `GET …/textures/{mid}` streams the material's image (for the material card thumbnail).
- `PATCH` sets `MaterialSpec.color` / `.transparency` like `MainWindow._colour_edited`. If a job holding the asset is
  running, the edit is stored and applied when that job ends → `202 {"applied":"after_job"}`; otherwise `200`.
  Both bump `materials_rev` and emit an `asset` event. Colour edits never invalidate fits or plans, only builds.
  The 3D preview recolours client-side; it does not refetch GLBs.

### 6.5 Fits

```
GET /api/v1/fits/{fit_id}                   -> Fit summary
GET /api/v1/fits/{fit_id}/lod/{n}.glb       -> GLB; n = 1,2,3 (optimise) or 1 (asis)
      ?deviation=1 (default)  adds _deviation_mm per vertex
      ?heat=1                 also bakes COLOR_0 from the heat ramp (fallback for viewers)
```

```json
{"fit_id":"fit_9b…","asset_id":"as_1a…","mode":"optimise",
 "levels":{"1":{"name":"Detailed","faces":6148,"est_bytes":410233,"heat_max_mm":8.0,"ratio":1.0},
           "2":{"name":"Medium","faces":2053,"est_bytes":185004,"heat_max_mm":8.0},
           "3":{"name":"Simple","faces":610,"est_bytes":41220,"heat_max_mm":32.0}},
 "src_faces":6148,"est_total_bytes":636457,"budget_bytes":2097152,
 "tol_medium_mm":8.0,"tol_simple_mm":32.0,"warnings":[],"materials_rev":3}
```

`heat_max_mm` per level = Qt `_show_opt` rule: L1 `max(tol_medium, 1)`, L2 `tol_medium`, L3 `tol_simple`
(asis: L1 only, `heat_max_mm` = 1, deviations are 0). `ratio` = `LodFits.detailed_ratio` (< 1: "Detailed 63 %",
0: "Detailed = Medium").

### 6.6 Plans

```
GET /api/v1/plans/{plan_id}          -> Plan summary {plan_id, asset_id, res_mm, quality, n_points, bbox_m, urls}
GET /api/v1/plans/{plan_id}.json     -> Plan JSON (§9.2)
GET /api/v1/plans/{plan_id}.svg      -> image/svg+xml (§9.1)
```

### 6.7 Builds

```
GET /api/v1/builds/{build_id}                  -> Build summary
GET /api/v1/builds/{build_id}/download.zip     -> application/zip, Content-Disposition: attachment; filename="<Name>.zip"
GET /api/v1/builds/{build_id}/files/{name}     -> one file (gsm, xml, texture)
```

```json
{"build_id":"bd_4e…","asset_id":"as_1a…","mode":"optimise","name":"chair",
 "gsm_name":"chair.gsm","gsm_bytes":187334,"budget_bytes":2097152,"over_budget":false,
 "lod_bytes":{"1":410233,"2":185004,"3":41220},"src_faces":6148,"out_faces":2053,
 "tolerance_used_mm":8.0,"textures":["chair_tex00.jpg"],"warnings":[],
 "reused":{"fit":true,"plan":true},
 "files":["chair.gsm","chair.xml","chair_tex00.jpg"],
 "urls":{"zip":"/api/v1/builds/bd_4e…/download.zip"}}
```

Zip layout: `<Name>/<Name>.gsm`, `<Name>/<texture files>` (and `<Name>.xml` with `?xml=1`). Textures must sit next to
the `.gsm` when the user loads it via Library Manager, so they share one folder.

### 6.8 Archicad and converter

```
GET  /api/v1/archicad            -> Status (cached; never blocks)
POST /api/v1/archicad/probe      -> 202; result arrives as an `archicad` event (scan can take up to ~8 s)
GET  /api/v1/archicad/surfaces   -> {"surfaces":[…]}   reserved, see §16 gap G3
GET  /api/v1/archicad/names?name=X -> {"name":"X","exists":bool,"suggestion":"X_v2"}   is X already a library part of the open project (409 archicad_not_connected, 400 bad_request)
```

```json
{"tapir":{"connected":true,"port":19723,"tapir_version":"1.2.3","checked":"…"},
 "archicad":{"version":30,"buildNumber":3000,"languageCode":"INT"},
 "converter":{"found":true,"path":"C:\\Program Files\\GRAPHISOFT\\Archicad 30\\LP_XMLConverter.exe"},
 "can_save":true,"can_send":true,"reason":null}
```

- Probe = `ArchicadLink.connect()` (ports 19723–19743, current/`OC_AC_PORT` first; `GetAddOnVersion` proves Archicad
  **and** Tapir answer), then `ArchicadLink.info()` for the `archicad` block (`API.GetProductInfo`).
- When: at server start, on `POST /probe` (status chip click), and right before every `send` job. It never runs in the
  engine lane (it is I/O), so a long fit does not hide Archicad.
- `can_send = tapir.connected and converter.found`; `can_save = converter.found`. `reason` is the human text for the
  disabled button ("Archicad 30 not installed: LP_XMLConverter not found", "Archicad/Tapir not running").

### 6.9 Local OS helpers (optional, but they make "Save to folder" feel native)

```
POST /api/v1/os/pick-folder   {start?}  -> {"folder": "…"} | 204 (user cancelled) | 501 not_supported
POST /api/v1/os/reveal        {build_id | path}  -> 204   (Explorer / Finder on the folder, like "Open folder" in v1)
```

pick-folder: Windows `powershell -NoProfile -STA` with `System.Windows.Forms.FolderBrowserDialog`; macOS
`osascript -e 'POSIX path of (choose folder)'`. No tkinter (Homebrew Python lacks it). On `501` the UI shows a
text field. reveal: `os.startfile` / `open -R`.

---

## 7. Progress, events, cancel, concurrency

### 7.1 SSE stream

`GET /api/v1/events` → `text/event-stream`, `Cache-Control: no-store`, `X-Accel-Buffering: no`, no Content-Length;
the response ends when the connection closes. One stream per tab.

```
event: hello
data: {"api":"1.0","instance_id":"i_51…","server_time":"…"}

id: 1042
event: job
data: {"job_id":"job_3c…","kind":"fit","state":"running","progress":0.42,"message":"clearance","asset_id":"as_1a…"}

event: job
data: {"job_id":"job_3c…","kind":"fit","state":"done","progress":1,"result":{…Fit summary…}}

event: archicad
data: {…Status…}

event: asset
data: {"asset_id":"as_1a…","materials_rev":4}

: ping
```

- `job` events: every state change, plus progress throttled to ≤ 10/s per job (the last value before a state change is
  always sent). Final events carry `result` or `error`.
- `id` is monotonic. Reconnects send `Last-Event-ID`; the server replays from a ring buffer of the last 500 events, or
  sends `event: resync` when it cannot (client then calls `GET /jobs?active=1`).
- `: ping` comment every 15 s keeps proxies and the idle-exit counter honest.
- A changed `instance_id` in `hello` means the server restarted and all ids are gone: the UI resets.
- Polling fallback: `GET /api/v1/jobs/{id}` returns the same `Job` object.

### 7.2 Engine callbacks → events

The engine calls `progress(fraction, message)` from the job thread and checks `cancel`. The adapter passes:

- `progress`: puts `(job_id, fraction, message)` into the event bus (thread-safe queue); never blocks.
- `cancel`: a `CancelFlag` — a `threading.Event` that is also callable. `simplify` calls `cancel.is_set()`,
  `plan2d` calls `cancel()`; both raise `simplify.Cancelled`. (Same 4-line class as `objcreator/ui/worker.py:CancelFlag`;
  copied into `server/jobs.py` because `ui/worker.py` imports PySide6.)

### 7.3 Cancel

`POST /jobs/{id}/cancel` sets the flag. Queued → `cancelled` at once. Running → `cancelled` when the engine raises
`Cancelled` or returns with the flag set (result dropped) — same rule as `Worker.run`.
`loaders.load` takes no cancel: a cancelled load is marked `cancelled` immediately, its thread runs to the end and
the result is discarded; the lane stays busy until then (next job shows `state:"queued", message:"waiting for
cancelled load to finish"`).

### 7.4 One engine lane, supersede rules

Engine jobs (`load, fit, plan, build, send`) run one at a time in FIFO order on one worker thread. `save` (file copy)
and the Archicad probe run outside the lane. Enqueueing applies the Qt window's rules:

| New job | Cancels (running or queued) |
|---|---|
| `load` | everything in the lane (a new file supersedes all) |
| `fit` for asset A | `fit` and `plan` for A |
| `plan` for A | `plan` for A |
| `build`, `send` | nothing; they queue |

Superseded ids are returned in `superseded` and get `cancelled` events with `error.code = "superseded"`.
The UI debounces slider input (400 ms, as in Qt) before posting a `fit`.

---

## 8. Mesh transfer (GLB)

Built by `server/glb.py` with trimesh (`trimesh.Scene.export(file_type="glb", include_normals=True)`), cached per
`(id, n, flags)`.

- **Coordinates**: vertex data in engine coordinates (metres, Z-up, bottom-centre origin). A root node `oc_root` carries
  the Z-up → Y-up rotation (`x, y, z` → `x, z, −y`), so any glTF viewer shows it upright. The web UI may drop that
  node's matrix and use a Z-up camera (`Object3D.DEFAULT_UP = (0,0,1)`) so plan JSON coordinates (§9.2) line up with
  the model without conversion.
- **Grouping**: one mesh node per material (parts concatenated; few draw calls, as `ui/views.group_by_material`).
  `node.extras = {"mid":"m2","parts":12}`; `?per_part=1` instead writes one node per part/fit with `extras.part`.
- **Materials**: `pbrMetallicRoughness` with `baseColorFactor` = `colour.srgb_to_linear(MaterialSpec.color)` (glTF
  factors are linear; the engine stores sRGB 0..1), alpha `1 − transparency`, `alphaMode: BLEND` when transparency > 0,
  `metallicFactor 0`, `roughnessFactor 0.8`, `doubleSided: true` (source meshes are often not closed).
  `material.extras = {"mid":"m2","name":"Fabric"}` so the UI can recolour by mid.
- **Textures**: when the material has a `texture` **and** the mesh has uv → `baseColorTexture` with
  `baseColorFactor` white. Images embedded in the GLB, downscaled to ≤ 2048 px (same cap as `build.TEX_MAX_SIDE`).
  Original: uv = `Part.uv`. LODs: only Detailed carries uv (`Fit.data["uv"]`); Medium/Simple are colour-only, exactly
  like the `.gsm` (the "colour twin" materials in `gdl.library_xml`).
- **Deviation**: `?deviation=1` adds the vertex attribute `_deviation_mm` (float32, one value per vertex, from
  `Fit.data["deviation_mm"]`; mm distance to the original part). three.js `GLTFLoader` exposes it as
  `geometry.attributes._deviation_mm`; the UI maps 0 → `heat_max_mm` onto `#3b6fd8 → #e8d76a → #e5534b` (the v1 ramp)
  in a shader or by writing a color attribute, so moving the legend does not refetch. `?heat=1` also bakes `COLOR_0`.
- **Size**: a 300 k-face original is ~10–15 MB of GLB; loopback transfer is not the bottleneck, export time is
  (~0.1 s per 10 k faces with trimesh). Results are cached so switching LOD tabs is instant after the first view.

---

## 9. Plan transfer

Built by `server/plan_out.py` from `model.Plan2D` (`bake_plan` output). Plan coordinates are engine XY (metres).

### 9.1 SVG

- `viewBox` in **millimetres** with y flipped once: `<g transform="scale(1,-1)">` around the content, so the SVG
  shows plan view (Y up) like Archicad.
- Groups and classes the UI styles with CSS (light/dark themes, no colours hard-coded except defaults):
  `g.oc-fill` (one `path`, `fill-rule="evenodd"`, from `Plan2D.fills`; always present, shown by the UI iff
  `use_fill`, §4.4), `g.oc-inner` (`Plan2D.inner`, closed per
  `Plan2D.is_closed(i)`, `data-z` = `inner_z[i]` in m), `g.oc-outline` (`Plan2D.outline` loops), `g.oc-dims`
  (bounding-box width/depth dimension lines + text in mm), `g.oc-origin` (cross at 0,0).
- All strokes `vector-effect="non-scaling-stroke"`; outline heavier than inner (cont pen vs inner pen in v1).
- No grid and no scale bar in the file: they depend on zoom and are drawn by the UI (adaptive grid + scale bar as in
  v1 `PlanView`).

### 9.2 JSON

```json
{"plan_id":"pl_2d…","units":"m","res_mm":0.6,"quality":"full","n_points":18233,
 "bbox":{"min":[-0.32,-0.36],"max":[0.32,0.36]},
 "outline":[[[x,y],…]],
 "inner":[{"pts":[[x,y],…],"closed":false,"z":0.45}],
 "fills":[[[[x,y],…],[[x,y],…]]],
 "dims":{"width_mm":640,"depth_mm":720,"height_mm":780,"A":0.64,"B":0.72,"ZZYZX":0.78}}
```

`fills` = list of regions, each `[exterior, hole, …]` (even-odd). `dims` = what the `.gsm` gets as A/B/ZZYZX
(bounding box of the drawn geometry). Coordinates rounded to 0.1 mm. The 3D Top view overlay ("Plan lines" in v1)
draws `outline` + `inner` at z = top of bbox.

---

## 10. Save, download, send

### 10.1 Save .gsm to folder (always available)

`save` job copies `<Name>.gsm` and its textures from `builds/<id>/` into `folder` (created if missing).
Existing file and `overwrite:false` → job fails with `409 exists`, `error.detail.suggested_name` =
`archicad.next_version_name(name, existing_names)` (e.g. `chair_v2`); the UI offers "Overwrite" / "Save as chair_v2"
(the latter = new `build` with that `archicad_name`, then `save`). The folder is remembered in prefs.

### 10.2 Download .zip

`GET /builds/{id}/download.zip`: `zipfile` writes a temp file in the workdir (deflate for xml, stored for images/gsm),
which is then sent with `Content-Length` (so the browser shows a real progress bar) and deleted. Works in every
browser through a normal link; it is the path when the user prefers the browser's download folder. Available
with or without Archicad running (only the converter is needed, for the build itself).

### 10.3 Send to Archicad

`send` job → (build if needed) → `ArchicadLink.embed(result, settings.archicad_name)`: copies `.gsm` + textures
into the embedded library folder `ObjectCreator`, never overwrites (bumps `_vN` if the name exists), reloads
libraries, and verifies by listing library parts. `embed.ok=false` with `reported_error` = "embedded but not
confirmed". The UI says "Ready in library as chair_v2 — place it from the Object tool". **No placing.**
If Tapir is not connected at enqueue time → `409 archicad_not_connected`; the UI shows Save as the primary button.

**Name conflicts (API 1.3).** Before sending, the UI calls `GET /archicad/names?name=<archicad_name or default>`. If
`exists`, it asks Overwrite / Rename (field prefilled with `suggestion`) / Cancel. The `send` job takes
`on_conflict`: absent or `"rename"` = old behaviour (embed bumps `_vN` when taken; the UI sends the chosen name as
`settings.archicad_name`); `"overwrite"` = `CopyFilesIntoEmbeddedLibrary` with `overwriteIfExists:true` into
`ObjectCreator`, then `ReloadLibraries` (up to 180 s) and verification: the replaced part gets a new MainGUID, so
`embed.replaced` = GUID changed; `embed.ok` is false if the old part stayed. Overwrite only replaces a part that
lives in the folder `ObjectCreator` of the embedded library.

### 10.4 No converter (Archicad 30 not installed)

`build`/`send`/`save` fail fast with `412 converter_missing` (message names `OC_LPXML` as the override). Optional
(M2 stretch): `build` with `"xml_only": true` writes the library-part XML with `gdl.library_xml` + textures into the
build folder and the zip, so the user can compile it later with LP_XMLConverter on a machine that has Archicad.

---

## 11. Errors

HTTP errors and failed jobs share one shape:

```json
{"error":{"code":"converter_missing","message":"Archicad 30 LP_XMLConverter not found; set OC_LPXML to its path",
          "detail":{},"retryable":false}}
```

| HTTP | code | When |
|---|---|---|
| 400 | `bad_request`, `bad_settings` (detail: `{field, reason}`), `bad_path` | validation |
| 401 | `unauthorized` | missing/wrong token |
| 403 | `forbidden_origin` | Origin check |
| 404 | `not_found` | unknown id/route |
| 409 | `busy` (asset locked), `exists` (save), `archicad_not_connected` | state conflicts |
| 410 | `evicted` | asset/fit/plan/build dropped from memory |
| 411 | `length_required` | upload without `Content-Length` |
| 412 | `converter_missing` | no LP_XMLConverter |
| 413 | `too_large` | upload limit |
| 507 | `insufficient_storage` | upload larger than free space in the workdir |
| 415 | `unsupported_file` | extension not in `loaders.SUPPORTED` (engine raises `ValueError`) |
| 421 | `forbidden_host` | Host check |
| 500 | `internal` | bug in the server |
| 501 | `not_supported` | e.g. pick-folder on this OS |
| (job) | `engine_error` | any engine exception; `detail = {"type":"RuntimeError","trace_tail":"…"}`; full traceback in `~/.objcreator/server.log` |
| (job) | `load_failed` | `loaders.load` raised (`FileNotFoundError`, `ValueError: no mesh geometry found`, reader errors) |
| (job) | `compile_failed` | `build.compile_xml` raised (`LP_XMLConverter produced no .gsm`, log tail in `detail.log_tail`) |
| (job) | `tapir_error` | `archicad.TapirError` during send |
| (job) | `cancelled`, `superseded` | §7 |

Warnings are never errors: they come as `warnings: [str]` on fit/build results, verbatim engine strings.

---

## 12. Versioning

- Path prefix `/api/v1`. Additive changes (new fields, endpoints, event types) keep v1 and bump the minor in
  `X-OC-Api` / `version.api` (`1.1`). Clients ignore unknown fields and unknown event types.
- Breaking changes → `/api/v2`, served side by side for one release.
- The web UI is shipped inside the same package, so client/server mismatches only happen with a stale tab across an
  update: the UI compares `hello.api` major and `instance_id` and reloads/resets.
- App version: `objcreator.__version__` = `"2.0.0.dev0"` on v2 (set in M2).
- History: `1.2` (2026-12-07) additive, §19: settings `lean`, `budget_mb` 0 = no limit; job kind `analyse`;
  `GET /assets/{id}/lean`; Asset fields `working_copy`, `lean_applied`. A 1.1 client keeps working (defaults: lean off,
  2 MB budget). `1.0` (2026-12-03) first issue. `1.1` (2026-12-07) additive: setting `use_fill`, `POST /os/pick-file`,
  errors `411 length_required` / `507 insufficient_storage`. A 1.0 client keeps working against a 1.1 server
  (it omits `use_fill` and gets the default). Note for users, not for clients: the **default plan output** changes
  (no fill unless `use_fill`), see §4.4.
- `server/__init__.py:API_VERSION` is the single source for `X-OC-Api`, `version.api` and `hello.api`.

---

## 13. Typical flows (for M3)

**Open a file (optimise)**: `POST /uploads` → `PUT …/files/chair.gltf`, `…/files/chair.bin`, `…/files/tex/wood.jpg`
→ `POST /jobs {kind:"load", source:{upload_id, main:"chair.gltf"}, settings, follow:["fit","plan"]}` → SSE `job` events
→ on load `done`: fetch `original.glb`, fill materials, set name = `default_name` → on fit `done`: fetch
`lod/2.glb` (the previewed LOD; others on demand) → on plan `done`: fetch `.svg` + `.json`.

**Move the tolerance slider**: debounce 400 ms → `POST /jobs {kind:"fit"}` (supersedes running fit/plan) → plan
re-queued only if a plan field changed (`invalidates`).

**Change unit / up / rotate / origin**: `POST /jobs {kind:"load", source:{upload_id, main}, follow:["fit","plan"]}`.

**Save**: `POST /jobs {kind:"build", asset_id, settings, fit_id, plan_id}` → `done` → `POST /jobs {kind:"save",
build_id, folder}` (or the zip link).

**Send**: `POST /jobs {kind:"send", asset_id, settings, build_id?}` → result `embed.name`.

**As-is**: same calls with `settings.mode = "asis"`; the LOD selector shows one level; budget bar = warning only.

---

## 14. Endpoint → engine mapping, and the thin adapters

### 14.1 Mapping (engine files are not edited)

| API | Engine call (file:function) | Adapter (new, `objcreator/server/`) |
|---|---|---|
| `GET /version` | `objcreator/__init__.py:__version__`, `objcreator/loaders.py:SUPPORTED` | `app.py:version()` |
| `GET /settings/schema`, `POST /settings/normalise` | `objcreator/model.py:Settings` (fields, defaults), `objcreator/archicad.py:sanitize_name` | `settings.py:schema()`, `settings.py:to_engine(json, mode) -> Settings`, `settings.py:keys(s) -> (load_key, fit_key, plan_key)` |
| uploads | – (validation: `objcreator/loaders.py:SUPPORTED`) | `uploads.py` |
| job `load` | `objcreator/loaders.py:load(path, s)` then `objcreator/simplify.py:merge_duplicate_materials(asset)`; default name `objcreator/archicad.py:sanitize_name(filename)` | `jobs.py:run_load()`, `state.py` (mids, retention) |
| `GET /assets/{id}/original.glb` | reads `model.Asset.parts` (`Part.mesh`, `Part.uv`), `model.MaterialSpec`; `objcreator/colour.py:srgb_to_linear` | `glb.py:asset_glb(asset, mids)` |
| `PATCH …/materials/{mid}` | mutates `model.MaterialSpec.color` / `.transparency` (as `ui/window.py:MainWindow._colour_edited`) | `state.py:edit_material()` |
| job `fit` (optimise) | `objcreator/simplify.py:fit_lods(asset, s, progress, cancel) -> LodFits` | `jobs.py:run_fit()` |
| job `fit` (asis) | `objcreator/simplify.py:fit_parts_ex(asset, s_faithful, progress, cancel) -> (fits, warnings, tol)` | `jobs.py:run_fit()` |
| `GET /fits/{id}/lod/{n}.glb` | `model.LodFits.level(n)` / `list[Fit]`; `Fit.mesh`, `Fit.data["uv"]`, `Fit.data["deviation_mm"]` | `glb.py:fits_glb(fits, materials, mids, deviation, heat_max)` |
| job `plan` | `objcreator/plan2d.py:bake_plan(asset, s, progress, cancel) -> Plan2D` | `jobs.py:run_plan()`, `plan_out.py:plan_json()`, `plan_out.py:plan_svg()` |
| job `build` (optimise) | `objcreator/build.py:build(asset, s, progress, cancel, lods=, plan=)` → `build_lods` | `jobs.py:run_build()` (reuse check by keys) |
| job `build` (asis) | `objcreator/build.py:build_asis(asset, s_faithful, progress, cancel, fits=, plan=)` (M4; fallback `build.build` legacy single-level) | `jobs.py:_make_build()` |
| setting `use_fill` | `objcreator/model.py:Settings.use_fill` (from main), read by `objcreator/gdl.py` 2D script | `settings.py:to_engine()` (guarded by field check, §4.4) |
| `POST /os/pick-file` | – (filter from `objcreator/loaders.py:SUPPORTED`) | `osutil.py:pick_file()` |
| converter status, `converter_missing` | `objcreator/build.py:find_converter()` (env `OC_LPXML`) | `archicad_status.py` |
| job `save` | `objcreator/archicad.py:next_version_name(name, existing)` for the conflict hint; files from `model.BuildResult.gsm_path/.xml_path/.textures` | `output.py:save(result, folder, overwrite, include_xml)` |
| `GET /builds/{id}/download.zip` | `model.BuildResult` | `output.py:zip_stream(result)` |
| `GET /archicad`, `POST /archicad/probe` | `objcreator/archicad.py:ArchicadLink.connect()`, `ArchicadLink.info()` | `archicad_status.py` (background thread, caches, emits `archicad` events) |
| job `send` | build as above, then `objcreator/archicad.py:ArchicadLink.embed(result, name)` | `jobs.py:run_send()` |
| `GET /archicad/surfaces` (reserved) | `objcreator/archicad.py:ArchicadLink.list_surfaces()` | `archicad_status.py` |
| `xml_only` build (optional) | `objcreator/gdl.py:library_xml(asset, fits, plan, s, textures)`, `objcreator/gdl.py:textured_materials` | `output.py:xml_only()` |
| **never exposed** | `objcreator/archicad.py:ArchicadLink.place` | – |

### 14.2 Module layout

Server (M2, Python stdlib + the engine's own deps; no new wheels):

```
objcreator/server/__init__.py        API_VERSION, APP_VERSION
objcreator/server/app.py             ThreadingHTTPServer, @route regex router, auth (token/cookie/Host/Origin),
                                     security headers, static files from objcreator/web/, SSE handler, CLI main()
objcreator/server/errors.py          ApiError(status, code, message, detail, retryable) -> §11 JSON
objcreator/server/events.py          event bus, SSE frames, ring buffer (500), 15 s ping, idle-exit counter
objcreator/server/jobs.py            CancelFlag, engine lane (1 thread), supersede rules, _do_load/fit/plan/build/send/save
objcreator/server/state.py           assets/fits/plans/builds registry, mids + aliases, retention (3 assets), workdir
objcreator/server/settings.py        schema, normalise, JSON -> model.Settings (modes, use_fill guard), fingerprints
objcreator/server/uploads.py         upload folders, chunked raw PUT to disk, path sanitising, 1 h sweep
objcreator/server/glb.py             asset_glb, fits_glb (trimesh Scene -> GLB, textures, _deviation_mm, heat COLOR_0)
objcreator/server/plan_out.py        Plan2D -> JSON, SVG
objcreator/server/output.py          save to folder (+ version-name hint), zip to temp file, (xml_only: not yet)
objcreator/server/archicad_status.py probe thread, converter check, status cache, `archicad` events
objcreator/server/osutil.py          pick-folder, pick-file, reveal, single-instance server.json, prefs.json
```

Web UI (M3, static, bundled offline, ES modules, no build step, no CDN):

```
objcreator/web/index.html            shell: header + status chip, mode tabs, viewport, plan pane, settings, actions
objcreator/web/css/app.css           light/dark themes via CSS variables
objcreator/web/js/api.js             fetch wrapper (§11 errors -> exceptions), EventSource + resync, XHR upload progress
objcreator/web/js/app.js             state machine: flows of §13, job tracking, buttons enabled/disabled with reason
objcreator/web/js/viewer.js          three.js viewport: GLTFLoader, orbit, Top/Front/Side/Iso ortho, linked original vs
                                     optimised, LOD selector, deviation heat from _deviation_mm, plan overlay
objcreator/web/js/plan.js            SVG plan view: fill/inner/outline toggles, adaptive grid, scale bar, dims
objcreator/web/js/settingsui.js      form generated from GET /settings/schema (groups, modes, invalidates)
objcreator/web/vendor/three/         three.module.js + addons (OrbitControls, GLTFLoader, BufferGeometryUtils),
                                     LICENSE, VENDORED.txt (version + source)
```

Rule: the server only **wraps** the engine. `loaders, colour, simplify, plan2d, gdl, build, archicad, model` are not
edited for v2; engine features (as `build_asis`, `use_fill`) arrive through the engine's own milestones / merges from
`main`, and the adapter feature-detects them.

Other v2 touch points (not engine): `objcreator/__main__.py` → start server instead of `objcreator.ui`;
`objcreator/selftest.py` → drop the PySide6/pyvista block, add a server smoke test (start on port 0, load the
procedural chair, fit, plan, GLB + SVG non-empty, build if converter present); `requirements.txt` → remove `PySide6`,
`pyvista`, `pyvistaqt`, `vtk`; `objcreator/ui/` stays on branch v1 only (delete on v2 when M3 reaches parity).

---

## 15. Server tech: stdlib `http.server` vs FastAPI/uvicorn

| | stdlib `ThreadingHTTPServer` | FastAPI + uvicorn |
|---|---|---|
| Extra install | **0 MB**, no new wheels | ≈ 10–12 MB installed (estimates, not measured): `pydantic-core` ≈ 5 MB native wheel, `pydantic` ≈ 2, `fastapi` + `starlette` ≈ 1.5, `uvicorn` + `h11` + `click` ≈ 1.5, `anyio`/`sniffio`/`idna`/`typing-extensions`/`annotated-types` ≈ 1.5, `python-multipart` ≈ 0.1. `uvicorn[standard]` adds ≈ 10 MB more (`httptools`, `websockets`, `watchfiles`, `pyyaml`; `uvloop` has no Windows wheel). |
| Native wheels to keep working on win_amd64 + macOS arm64/x86_64 | none | `pydantic-core` (Rust); one more thing for `--only-binary :all:` and PyInstaller to get right on both OSes |
| SSE | ~40 lines: write `event:/data:` + `flush()` in the handler thread | `StreamingResponse` / `sse-starlette` |
| Uploads | raw `PUT` body read in chunks (chosen design anyway) | same, or multipart via `python-multipart` |
| Concurrency model | thread per connection — matches the engine (threads + process pool); no asyncio↔thread bridging | async loop; engine jobs must go through `run_in_threadpool`, progress back via `call_soon_threadsafe` |
| Validation / docs | hand-written (`settings.py`) | pydantic models + OpenAPI for free |
| Code to write | ~500–700 lines (router, auth, SSE, static) | ~300–400 lines |
| PyInstaller | trivial | needs hidden imports for uvicorn loops/protocols |

**Recommendation: stdlib.** Against today's ≈ 1.15 GB install, 10–12 MB is under 1 %, so size alone does not
decide it. The deciding points: no extra native wheel on the Mac/Windows matrix (goal 5, 50/50 parity), no
asyncio bridge around a thread-and-process engine, and the API is small (≈ 25 routes, one SSE stream, no WebSocket).
Implementation notes for M2: `protocol_version = "HTTP/1.1"`, `daemon_threads = True`, `allow_reuse_address = False`
on Windows, a dict-of-regex router, `json.dumps(..., separators=(",",":"))`, `Content-Length` on every non-stream
response, and `Connection: close` on the SSE response. Revisit FastAPI only if a later milestone needs WebSockets,
OpenAPI clients, or many more routes.

What the install loses in v2 (from `requirements.txt` and the plan): `PySide6` (531 MB), `vtk` (202 MB), `pyvista`,
`pyvistaqt`, `matplotlib` (pulled by pyvista, 23 MB) → ≈ 0.75 GB less. `ifcopenshell` (125 MB) becomes on-demand (M0).
Remaining heavy deps: `scipy`, `numpy`, `trimesh`, `shapely`, `rhino3dm`, `assimp-py`.

---

## 16. Gaps, risks, open points

| # | Item | Effect | Proposal |
|---|---|---|---|
| G1 | ~~`build.build` legacy path (asis) ignores `lods=`/`plan=`~~ | – | **closed** (M4, `build.build_asis(..., fits=, plan=)`, commit `9a4ec68`) |
| G2 | ~~asis `.gsm` exposes `iDetLevel3D`; "switch to hybrid" warning~~ | – | **closed** (M4: `iDetLevel3D` fixed + hidden) |
| G3 | `MaterialSpec.ac_surface` is in the model but `gdl` never writes it | an Archicad-surface picker would do nothing | keep `/archicad/surfaces` reserved; add to gap log; implement in gdl later |
| G4 | `loaders.load` has no progress or cancel | big .3dm/.ifc loads show one tick and cannot be stopped (thread runs out) | accepted for v2.0; indeterminate bar in UI |
| G5 | `simplify.merge_duplicate_materials` runs inside each fit and re-indexes materials | material indices unstable | stable `mid` + aliases (§5.4) |
| G6 | `build._prepare_textures` rewrites `asset.materials` texture refs in place | a later build/send reuses already processed images (handled by engine via `_same_file`) | nothing; mids follow position |
| G7 | No converter without an installed Archicad 30 | "works without Archicad" means *not running*, not *not installed* | clear `reason` text; optional `xml_only` |
| G8 | ~~`__version__ = "0.1.0"`~~ | – | **closed** (M2: `2.0.0.dev0`) |
| G9 | `Settings.plan_mode` unused | – | not exposed |
| G10 | `Settings.use_fill` exists on `main` only (being added 2026-12-07) | on v2 the setting is accepted but the engine keeps filling | merge `main` → v2; adapter field-check makes it live with no API change (§4.4) |
| G11 | `loaders.load` reads a 200 MB+ scan fully into RAM (trimesh) | upload streaming keeps the server lean, the engine still needs the RAM | outside the API; engine fix `1999a7b` (OOM on large scans) |
| R1 | Process pool started from a non-main thread inside a frozen exe | worked under Qt (QThread), expected to work under a plain thread | covered by the M2 selftest in the frozen build (M6) |
| R2 | Large originals (≥ 300 k faces) → GLB export time and browser memory | first view slow | cache; `scene_warning`; optional `?per_part=0` default already minimises nodes |
| R3 | Token in `server.json` on disk | another local user process of the same account could read it | same trust boundary as the user's files; file is user-only |
| R4 | SSE behind antivirus "web shields" that buffer responses (some Windows AV) | progress arrives in bursts | `X-Accel-Buffering: no`, 15 s ping; polling fallback `GET /jobs/{id}` every 1 s if no event for 5 s while a job runs |

---

## 17. Decision log

| # | Date | Decision | Alternatives considered | Why |
|---|---|---|---|---|
| D1 | 12-03 | stdlib `ThreadingHTTPServer`, no web framework | FastAPI + uvicorn; aiohttp | 0 MB, no native wheel on the Mac/Windows matrix, thread model = engine model (§15) |
| D2 | 12-03 | **SSE** (one stream) for progress, plain `POST` for commands | WebSocket; long-poll | Traffic is server → client only; `EventSource` has auto-reconnect and `Last-Event-ID` replay built in; stdlib has no WebSocket server (hand-written handshake + framing, or a dependency); SSE is plain HTTP, so the same auth/Host/Origin checks apply. Cost: one long-lived connection per tab (HTTP/1.1 allows 6 per host; we use 1). |
| D3 | 12-03 | Random port + per-launch token (query once → HttpOnly SameSite=Strict cookie; header for scripts), bind 127.0.0.1, Host + Origin checks, no CORS | fixed port; no token ("loopback is enough") | Loopback alone does not stop other web pages (CSRF, DNS rebinding) from calling a localhost API; token + Host + Origin does. The query token leaves the address bar via a 303. |
| D4 | 12-07 | As-is is `settings.mode`, not a job `kind` | separate `asis` kind (as the M1 brief lists it) | Same stages, ids, reuse keys and cancel rules; a kind per mode would double `fit/build/send` and complicate reuse when the user flips tabs. `mode` is part of `fit_key`, so a fit is never reused across modes. |
| D5 | 12-03 | Raw-body `PUT` per file, streamed to disk; plus `source.path` for local files | multipart `POST`; base64 JSON | No multipart parser in stdlib 3.13 (`cgi` removed); constant memory for 2 GB files; multi-file sources (gltf + bin + textures) keep relative paths. `path` avoids copying at all on localhost. |
| D6 | 12-03 | GLB with embedded textures; deviation as vertex attribute `_deviation_mm` (+ optional baked `COLOR_0`) | OBJ/MTL; JSON vertex arrays; heat baked only | three.js loads GLB natively; one request per mesh; the raw deviation lets the UI move the heat legend without refetching. |
| D7 | 12-03 | Plan as SVG (display) **and** JSON (overlay, dims) | SVG only; canvas raster | SVG styles via CSS per theme; JSON gives exact coordinates for the 3D Top overlay and dimensions. |
| D8 | 12-03 | One engine lane (one heavy job at a time) + the Qt window's supersede rules | job pool | The engine already parallelises inside (`simplify._run_pool`); two jobs only slow each other. |
| D9 | 12-03 | Save .gsm to folder and Download .zip always offered; Send only when Tapir answers | Send as the only primary action | Plan goal 3. Send = embed only, never place. |
| D10 | 12-03 | URL-major versioning (`/api/v1`) + minor in `X-OC-Api` / `hello` | header-only; none | UI ships with the server; only stale tabs mismatch, and `hello` lets them reload. |
| D11 | 12-07 | `use_fill` default `false`, invalidates `build` only; UI Fill toggle = the setting; adapter feature-detects the engine field | invalidate `plan`; fill as a UI-only view option | Fills are always baked (cheap), so toggling must not re-bake; preview must equal output. |

## 18. Spec ↔ code status (v2 @ `1999a7b`, 2026-12-07)

Checked against `objcreator/server/` and `objcreator/web/`. *todo* = added by this revision, not yet in code
(small follow-up, standard tier):

| Item | Status |
|---|---|
| Routes §6.1–6.9, SSE §7, auth §3, 1.0 settings fields, mids, supersede, `build_asis` reuse | implemented |
| `use_fill`: entry in `server/settings.py:_FIELDS` (group `object`, `invalidates:["build"]`), guarded pass-through in `to_engine`, UI Fill toggle bound to it, fill-attribute fields disabled when false | *todo* |
| `API_VERSION = "1.1"` in `server/__init__.py` | *todo* (with `use_fill`) |
| `POST /api/v1/os/pick-file` (`osutil.pick_file`) + UI "Open local path…" (picker or pasted path) | *todo* |
| `411` code `length_required` (today `411` with code `bad_request`); `507 insufficient_storage` via `shutil.disk_usage` before writing | *todo* |
| `kind:"asis"` → `400` with `detail.hint` | *todo* (today generic `400 bad_request`) |
| Upload progress via `XMLHttpRequest`, zip via temp file + `Content-Length` | implemented (spec text updated to match code) |
| `xml_only` build (§10.4) | not implemented (optional) |
| API 1.2 (§19): `lean`, `budget_mb` 0, kind `analyse`, `GET /assets/{id}/lean`, `working_copy`, full-res as-is | implemented (engine + server, main 2026-12-07); web UI controls *todo*. `API_VERSION` constant still `"1.0"` until the 1.1 rows above land (selftest asserts it) |

---

## 19. API 1.2: convert any file as-is, lossless clean, user budget (2026-12-07)

Product rule: the goal is converting ANY 3D file into an Archicad object; shrinking is a feature, never forced.

### 19.1 As-is keeps the full mesh; pre-decimation is a working copy

- Files with more than 500 k triangles (`loaders.PREDECIMATE_FACES`) are still pre-decimated at load to a ~250 k
  working copy (`loaders.WORK_FACES`): `asset.parts`, used for the preview GLB, the plan bake (2D always comes from the
  working copy) and every Optimise level. Load time / RAM are unchanged.
- **As-is 3D never uses the working copy.** `loaders.full_asset(asset)` gives the full-resolution meshes: kept at load
  when the load job's settings are `mode:"asis"` (`asset.full_parts`, one extra copy), otherwise re-read from the
  source file the first time an as-is fit / build / analyse needs them (job message `"loading full resolution"`, about
  one load time). Switching mode therefore never needs a reload.
- As-is `.gsm` text is streamed to disk (`gdl.write_library_xml`), so a multi-million-face mesh never exists as one
  string. Expect a large `.gsm` (~200 B per textured triangle); `budget_mb` stays a warning threshold for as-is.
- **Known limit (measured 2026-12-07):** a 2,867,200-face textured scan (~600 MB 3D script) makes Archicad 30's
  `LP_XMLConverter` crash (`Symbol file write error (code -7003)`). The build job then fails with `compile_failed`
  and a message naming the size ("too large for one Archicad object"). The threshold between 50 MB (works) and
  600 MB (fails) is not yet measured; splitting the body into macro parts is the open follow-up.
- `GET /fits/{id}/lod/1.glb` of an as-is fit on a reduced asset serves the working copy (same as `original.glb`).
- Fit summary `src_faces` / build `src_faces` of an as-is fit on a reduced asset = full-resolution faces.
- Asset summary adds:
  `"working_copy":{"reduced":true,"source_faces":2867200,"full_loaded":true,"note":"decimated 2,867,200 -> 249,987 triangles (full resolution kept for as-is)"}`
  and `"lean_applied":["parts"|"full"]`.

### 19.2 Lean (lossless clean), `settings.lean`

Never changes visible geometry or texture appearance (engine `objcreator/lean.py`, module docstring = full rules):
- weld vertices with identical position + uv; drop faces with a repeated vertex or zero area, exact duplicate faces
  with the same winding (opposite-winding back faces are kept), unreferenced vertices / uv;
- drop parts provably hidden: bbox ≥ 0.5 mm inside a watertight, opaque (transparency 0, no Archicad surface) part and
  every sampled vertex inside it. They would still have shown in a section cut through the container (report note);
- merge identical materials, drop unused materials (mids of merged materials become `aliases`, `materials_rev` bumps);
- textures: byte-identical files de-duplicated; JPEG metadata segments removed without re-encoding (EXIF kept when the
  orientation is not 1, ICC kept unless sRGB); PNG text / time / EXIF / sRGB-ICC chunks removed, then `optimize`
  re-encode only when the decoded pixels are identical and the file shrinks (≤ 2048 px; bigger ones are resampled by
  the build anyway); textures no part maps with uv are dropped (they were never embedded);
- GDL text: `", "` → `","`, no comments, no indentation (about 10–15 % of the 3D script).
Applied to the stored asset by the first fit / build with `lean:true` (target `parts`; as-is on a reduced asset:
target `full`), once per target. Because it is lossless it is not undone when `lean` is switched off again.

### 19.3 LeanReport (`kind:"analyse"` result, `GET /assets/{id}/lean`)

```json
{"asset_id":"as_1a…","target":"full","mode":"asis","applied":false,
 "counts":{"duplicate_vertices":0,"unreferenced_vertices":0,"degenerate_faces":0,"duplicate_faces":0,
           "enclosed_parts":0,"enclosed_faces":0,"empty_parts":0,"duplicate_materials":0,"unused_materials":0,
           "duplicate_textures":0,"unused_textures":0,"texture_metadata_bytes":0},
 "parts_before":1,"parts_after":1,"faces_before":2867200,"faces_after":2867200,
 "vertices_before":1618400,"vertices_after":1618400,
 "gsm_bytes_before":598737453,"gsm_bytes_after":526708395,"gdl_compact_bytes":72029058,
 "texture_bytes_before":16424705,"texture_bytes_after":16424705,
 "textures":[{"name":"scan_8k.jpg","bytes":16424705,"bytes_after":16424705,"actions":[]}],
 "notes":["…"]}
```
- `gsm_bytes_*`: estimated as-is (faithful) 3D script + fixed overhead (`simplify.mesh_bytes`, now within a few % of
  the real text; plan lines excluded). Textures are separate files next to the `.gsm`, reported separately.
- `mode` / `target` follow the request settings: `asis` on a reduced asset analyses the full-resolution meshes.
- After an applied lean the cached report has `applied:true` and real texture sizes.

### 19.4 Budget

`budget_mb` 0 (or `null`) = no limit: Optimise skips the budget loop (Detailed = full faithful level, Medium / Simple
at the set tolerances); as-is gets no size warning. Fit/Build summaries then carry `budget_bytes: 0`,
`over_budget: false`. Default stays 2 MB. Engine: `Settings.budget_bytes` 0 / None, `Settings.has_budget`.

### 19.5 Full-resolution textures, `settings.full_textures` (bool, default false)

`true` skips the build's downscale of textures larger than 2048 px (`build._prepare_textures`, `Settings.full_textures`);
originals are copied / re-saved at full size (lossless metadata strip from `lean` still applies). Invalidates `build` only.
The web UI sets it to `true` when switching to as-is and `false` for Optimise (the user can change it either way).
