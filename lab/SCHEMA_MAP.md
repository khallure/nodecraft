# Nodecraft — Verified DaVinci Resolve 20.3.2 `.drx` Schema & API Map

Captured and diffed directly against real `.drx` still exports from **DaVinci Resolve Studio `20.3.2.9`** using `lab/drx_diff.py` and verified end-to-end with `lab/drx_proto.py` and `lab/test_roundtrip_merge.py`.

---

## 1. Python Runtime Compatibility

| Interpreter / Env | `PySide6` | `fusionscript.dll` | Notes |
| --- | --- | --- | --- |
| Official CPython `3.14.8` `.venv` | `6.12.1` (`cp310-abi3`) | Loads & runs live API calls | **Verified runtime lock.** Includes Python stdlib `compression.zstd` |
| Standalone `cpython-3.12` (`uv`) | `6.12.1` | Segfault `0xC0000005` on import | Incompatible ABI / DLL loader behavior; do not use |

---

## 2. `.drx` XML Container & Compression Wrapper

1. Root element: `<Gallery::GyStill DbId="<uuid>">` (XML tags use Resolve's `Namespace::Tag` form such as `<ListMgt::LmVersion>`; standard `xml.etree.ElementTree` requires temporary `::` escaping before parsing).
2. Grade payload lives inside `<pClipFullVer>/<ListMgt::LmVersion>`:
   - `<HasCorrection>`: `"true"` when any grade or node-tree edit exists, `"false"` on a freshly reset single-node clip.
   - `<Body>`: uppercase/lowercase hex-encoded binary payload:
     - Byte `0` = `0x81` prefix byte.
     - Bytes `1..` = standard **Zstandard** frame (`28 b5 2f fd` magic), decompressed via `compression.zstd`.
     - Inside the Zstd frame = raw **Protobuf** wire message.
3. **Import Stability Rules for `ApplyGradeFromDRX`:**
   - Replace `<Gallery::GyStill DbId="...">` (and any `<ListMgt::LmVersion DbId="...">` / nested `DbId` attributes) with fresh UUIDs before importing a modified `.drx`, preventing Resolve gallery cache collisions.
   - Clear thumbnail payload `<ClipThumbnails/>` (and `<HasCorrection>true</HasCorrection>`) when rewriting the clip body so Resolve does not reject mismatched preview buffers.
   - Wait `~0.25-0.35s` after `ApplyGradeFromDRX(..., 0)` before calling `item.GetNodeGraph()`, and always re-fetch the graph handle from the `TimelineItem` afterwards.

---

## 3. Graph Protobuf Layout (`pClipFullVer.Body`)

Top-level message:
- `f1` (message): `Graph`
- `f4` (varint): graph revision counter (`rev * 2`)

Inside `Graph` (`top.f1`):
- `f1` (varint): selected Corrector node ID
- `f3` (message): source / timeline frame dimensions (`1920x1080` in lab exports)
- `f7` (repeated message): Corrector nodes in graph order
- `f8` (repeated message): serial node-to-node connections (`{1: src_id, 3: dst_id, 5: 64, 6: 64, 7: edge_id}`)
- `f9` (message): Graph Input Port (`{1: in_id, 2: 80, 3: {1: conn_id, 2: 64, 3: in_id, 4: head_id}}`)
- `f10` (message): Graph Output Port (`{1: out_id, 2: 64, 3: {1: conn_id, 2: 64, 3: out_id, 4: tail_id}}`)
- `f11` (varint): `1`
- `f12` (varint): `rev * 2`

### Topology & ID Allocation Invariants

1. Scan all existing IDs including `f9.f1`, `f9.f3.{f1,f3,f4}`, `f10.f1`, `f10.f3.{f1,f3,f4}`, and `f8[*].f7` before allocating new IDs.
2. Maintain strict monotonic ID allocation: `node_ids < in_id < out_id < conn_ids`.
3. Every serial edge (`Graph.f8`) **must** carry a unique `edge_id` in `f7`; omitting or duplicating `f7` drops downstream links or crashes Resolve on `ApplyGradeFromDRX`.
4. Always preserve explicit `f9.f3` (`Input -> first node`) and `f10.f3` (`last node -> Output`) link structs, including on untouched/single-node updates, so Resolve never leaves green RGB / blue Alpha pipes disconnected.

---

## 4. Corrector Node Fields (`Graph.f7[*]`)

- `f1` (varint): unique node ID
- `f2` (varint): 1-based ordinal (`4294967295` on a freshly reset single-node clip)
- `f4` (varint): horizontal canvas X coordinate (`190` start, `+256` per serial step)
- `f5` (varint): vertical canvas Y coordinate (`180` default)
- `f6` (string): UTF-8 node label (omitted when unlabeled)
- `f7` (varint): `1`
- `f8` (varint): node type (`44` = Corrector)
- `f9` (message): Corrector parameter bag
- `f10` (message): node metadata / ResolveFX bag
- `f12` (varint): node revision (`rev`)

---

## 5. Verified Corrector Parameter IDs (`node.f9`)

Envelope layout when parameters exist:
- `node.f9.f1.f1 = 1`
- `node.f9.f1.f3 = 1`
- `node.f9.f1.f6.f2.f1 = 1`
- `node.f9.f1.f6.f2.f3[*]`: repeated entries `{1: param_id, 2: value_bag}` sorted ascending by `param_id`
- `node.f9.f2 = bytes.fromhex("0304050612")` (processing order)

| Param ID | Field Path | Wire / Type | Verified Meaning |
| --- | --- | --- | --- |
| `100663301` | `f2.f1` | `f32` | CDL / Primary Saturation (e.g., `1.15`) |
| `100663320..100663322` | `f2.f1` | `f32` | CDL Offset R / G / B |
| `100663325..100663327` | `f2.f1` | `f32` | CDL Slope R / G / B |
| `100663330..100663332` | `f2.f1` | `f32` | CDL Power R / G / B |
| `2248146955` | `f2.f1` | `f32` | Observed `0.0` alongside `01_cdl.drx` export |
| `2248147099` | `f2.f2` | `varint` | Observed `2` alongside `01_cdl.drx` export |
| `2248147110` | `f2.f2` | `varint` | RGB Mixer mode (`4` = Monochrome) |
| `2248147136` | `f2.f1` | `f32` | Pivot (`0.400` in `05b_tone_contrast150.drx`) |
| `2248147137` | `f2.f1` | `f32` | Contrast (`1.25` -> `1.50`) |
| `2248147216` | `f2.f1` | `f32` | Highlights (`-25.0`) |
| `2248147217` | `f2.f1` | `f32` | Shadows (`+25.0`) |
| `2248147221` | `f2.f1` | `f32` | Color Temp (`250.0`, `500.0`, `-180.0`) |
| `2248147222` | `f2.f1` | `f32` | Tint (`15.0`, `12.0`) |
| `2248148486` | `f2.f24.f1[0..6]` | `{f1: 1, f2?: f32, f3: f32, f4?: f32}` | Color Slice 7-band array (`0=Red, 1=Skin, 2=Yellow, 3=Green, 4=Cyan, 5=Blue, 6=Magenta`): `f2` = Density (`[-1.0, 1.0]`, omitted when `0.0`), `f3` = Saturation (`[0.0, 2.0]`, default `1.0`), `f4` = **negated** UI Hue (`-hue`, `[-0.5, 0.5]`, omitted when `0.0`). Verified via `07_color_slice.drx`, `t2_fx_modified.drx`, and `t2_all_fx_readback.drx` |

---

## 6. Verified Node Metadata & ResolveFX (`node.f10.f1[*]`)

Entries sorted ascending by `meta_id`:
- `3221225473` (`f2.f2` varint): `2` = node enabled, `0` = node bypassed/disabled
- `3221225545` (`f2.f5` str): ResolveFX plugin ID
- `3221225566` (`f2.f5` str): OFX instance ID `"OfxImageEffectContextFilter_<uuid>_<node_id>"`
- `3221225571` (`f2.f4` varint): OFX flag A (`0` for CST / Film Grain / Halation; `1` for Glow / Vignette)
- `3221225607` (`f2.f21` msg): OFX parameter bag:
  - `f1 = 5195353`, `f2 = plugin_id`, `f3 = "OfxImageEffectContextFilter"`, `f4 = 1`
  - `f5[*]`: repeated `{1: param_name, 2: {2: f64 (wire 1, <d) | 3: varint | 5: str}}` sorted alphabetically by `param_name` (verified via `t2_fx_modified.drx` & `t2_all_fx_readback.drx`)
- `3221225682` (`f2.f4` varint): OFX flag B (`0` for CST / Film Grain / Halation; `1` for Glow / Vignette)
- `3221225692` (`f2.f4` varint): `1` when Color Slice is active on the node

### Captured Native ResolveFX Plugin IDs & Verified Params

| Node / Tool | Plugin ID | `resolvefxVersion` | Flags `(A, B)` | Verified Keys / Enum Values & Wire Types |
| --- | --- | --- | --- | --- |
| Color Space Transform | `com.blackmagicdesign.resolvefx.colorspacetransformv2` | `"1.4"` | `(0, 0)` | `doFwdOOTF` (`varint` `0`/`1`), `doInvOOTF` (`varint` `0`), `inputColorSpace` (`str`), `inputGamma` (`str`), `outputColorSpace` (`str`), `outputGamma` (`str`). **Verified Working Space:** `DWG_COLORSPACE`, `DAV_INTER_OETF_GAMMA`. **Verified Output Space/Gammas (`t2_all_fx_readback.drx`):** `REC709_COLORSPACE` + `TWOPOINTFOUR_GAMMA` / `TWOPOINTTWO_GAMMA` / `REC709_APPLE_GAMMA`. **Verified Camera Input Pairs (`t2_cst_batch_readback.drx`):** Sony (`SGAMUT3CINE_COLORSPACE`/`SGAMUT3_COLORSPACE` + `SONY_SLOG3_GAMMA`), ARRI (`ALEXA3_COLORSPACE` + `LOGC_EI800_GAMMA`, `ARRI_LOGC4_COLORSPACE` + `LOGC4_EI800_GAMMA`), Canon (`CANONLOG2_COLORSPACE` + `CANONLOG2_GAMMA`/`CANONLOG3_GAMMA`), Panasonic (`VLOG_COLORSPACE` + `PANASONIC_VLOG_GAMMA`), Apple (`REC2020_COLORSPACE` + `APPLE_LOG_GAMMA`), Blackmagic (`BMDVIDEOV5_COLORSPACE` + `BMDFILMV5_GAMMA`), Fujifilm (`REC2020_COLORSPACE` + `FLOG_OETF_GAMMA`/`FLOG2_OETF_GAMMA`, `FGAMUT_C_COLORSPACE` + `FLOG2_OETF_GAMMA`), RED (`RWG_COLORSPACE` + `RED_LOG3G10_GAMMA`), DJI (`DGAMUT_COLORSPACE` + `DJI_DLOG_GAMMA`), Nikon (`REC2020_COLORSPACE` + `NLOG_OETF_GAMMA`) |
| Film Grain | `com.blackmagicdesign.resolvefx.filmgrain` | `"3.2"` | `(0, 0)` | `filmGrainPresets` (`str`, e.g. `"GRAIN_PRE_CUSTOM"`), `GrainStrength` (`f64` `[0.0, 1.0]`, default `0.15`), `GrainSize` (`f64` `[0.0, 1.0]`, default `0.66`), `Textureness` (`f64` `[0.0, 1.0]`, default `0.70`) |
| Halation | `com.blackmagicdesign.resolvefx.halationplugin` | `"1.1"` | `(0, 0)` | `dyeReflStrength` (`f64` `[0.0, 1.0]`, default `0.50`), `dyeReflspread` (`f64` `[0.0, 1.0]`, default `0.333`), `isolationSharp` (`f64` `[0.0, 1.0]`, default `0.20`) |
| Glow | `com.blackmagicdesign.resolvefx.glow` | `"1.8"` | `(1, 1)` | `inputAlphaUsage` (`str` `"InputAlphaMasksSources"`), `threshold` (`f64` `[0.0, 1.0]`, default `0.75`), `spread` (`f64` `[0.0, 2.0]`, default `0.50`), `brightness` (`f64` `[0.0, 2.0]`, default `0.50`), `opacity` (`f64` `[0.0, 1.0]`, default `0.50`) |
| Vignette | `com.blackmagicdesign.resolvefx.vignette` | `"1.2"` | `(1, 1)` | `size` (`f64` `[0.125, 1.0]`, default `0.50`), `softness` (`f64` `[0.0, 1.0]`, default `0.50`), `transparency` (`f64` `[0.0, 1.0]`, default `0.0`; UI Opacity = `1.0 - transparency`) |

---

## 7. Resolve `20.3.2.9` Scripting API Pitfalls

1. `GalleryStillAlbum.ExportStills([still], folderPath, prefix, "drx")` silently returns `False` if Resolve's **Gallery** UI panel is collapsed, and benefits from `~0.25-0.5s` settle after `Timeline.GrabStill()`.
2. `TimelineItem.SetCDL(...)` requires **all 5 keys** (`NodeIndex`, `Slope`, `Offset`, `Power`, `Saturation`); omitting `Offset`, `Power`, or `Saturation` causes Resolve to return `False`.
3. Every native node created/updated by `lab/drx_proto.py` (`USER_MANUAL` preserved + `BASE`, `TONE`, `BW`, `CST OUT`) passed `ApplyGradeFromDRX`, Resolve Color Page live UI/Inspector checks, `SetCDL`, and `SetNodeEnabled`.
4. **Live Frame Capture & Bypass (`ExportCurrentFrameAsStill` + `SetNodeEnabled`):** Verified in Resolve `20.3.2.9` that bypassing Nodecraft nodes via `Graph.SetNodeEnabled(idx, False)` settles within `~0.15–0.18s` so `Project.ExportCurrentFrameAsStill` captures pixel-exact Before/After frames (`0.00000` residual vs ungraded clip). Note: `Timeline.GetCurrentClipThumbnailImage()` can return `None` in some single-clip Color Page states, so `ExportCurrentFrameAsStill` is the primary capture path.

---

## 8. Verified Color-Science Transfer Signs & Native `SKIN` Node (Tahap 3)

Empirically verified directly on rendered `1920x1080` frames from **DaVinci Resolve Studio `20.3.2.9`**:

| Control | Verified Resolve Direction | Perceptual OkLab / OkLCh Mapping |
| --- | --- | --- |
| `BASE` WB Temp (`2248147221`) | `+Temp` warms (raises R relative to B) | `+OkLab b` (yellow-warm) |
| `BASE` WB Tint (`2248147222`) | `+Tint` adds magenta (raises R+B, lowers G) | `+OkLab a` (magenta-red) |
| Color Slice UI `Hue` (`2248148486.f4`, negated on wire) | `+UI Hue` shifts Magenta toward Blue | **Opposite** to polar OkLCh angle (`-delta_h_deg`) |
| Color Slice `Density` (`2248148486.f2`) | `+Density` deepens / darkens luma | `-OkLab L` (richer/deeper) |
| Native `SKIN` node (`MANAGED_ORDER` post-`COLOR`) | Reuses verified Color Slice 7-band payload with band `1` (`Skin`) active and bands `0,2..6` neutral | Round-trip verified via `ApplyGradeFromDRX` + ColorSlice UI icon + `ExportStills("drx")` readback |

---

## 9. Verified v1.2 Schemas (ColorSlice `Center`, `LOOK`, Grain Presets & `RATIO`)

Empirically captured and round-trip verified on **DaVinci Resolve Studio `20.3.2.9`** via `lab/capture_v12_schemas.py`:

| Feature / Node | Identifier / Param ID | `resolvefxVersion` / Wire Format | Verified Keys & Empirical Proof |
| --- | --- | --- | --- |
| Color Slice `Center` | Param `2248148487` (`node.f9.f1.f6.f2.f3[*]`) | `entry.f2.f12.f1` = 28-byte packed `<7f` (`Red, Skin, Yellow, Green, Cyan, Blue, Magenta`) | Round-trip verified `[+0.20, 0, 0, 0, 0, -0.15, 0]` exact float readback + live frame delta `0.00035` vs `Center=0`; omitted when all `0.0`. |
| `LOOK` (Film Look Creator) | `com.blackmagicdesign.resolvefx.filmlook` | `"1.4"`, Flags `(0, 0)` | `globalPreset` (`str`: `"GlobalPresetCleanSlate"` / `"GlobalPresetCustom"`), `colourBlend` (`f64`), `effectsBlend` (`f64`), `filmLookCore` (`str`: `CoreLookCinematic`, `CoreLookRochester`, `CoreLookAkasaka`, `CoreLookElated`, `CoreLookVintage`), `filmLookBlend` (`f64`), `colorBleachBypass` (`f64` `[0,1]`), `colorFade` (`f64` `[0,1]`), `colorHighlights` (`f64` `[0,1]`), `colorPostSat` (`f64` `[0,3]`), `colorRichness` (`f64` `[0,3]`), `colorContrast2` (`f64`), `colorSourceTint` (`f64`), `splitIsEnable` (`varint`), `splitToneMode` (`str`), `splitIsProtectNeutrals` (`varint`), `splitAmount` (`f64`), `splitAngle` (`f64` `[0,360]`), `splitPivot` (`f64` `[0,1]`), `flickerIsEnable` (`varint`), `flickerAmount` (`f64`), `flickerRate` (`f64`), `gateWeaveIsEnable` (`varint`), `gateWeaveAmount` (`f64`), `gateWeaveRate` (`f64`); disable overlapping FX (`vignetteIsEnable=0`, `halationIsEnable=0`, `bloomIsEnable=0`, `grainIsEnable=0`, `filmGateIsEnable=0`). |
| `GRAIN` Stock Presets | `com.blackmagicdesign.resolvefx.filmgrain` | `"3.2"`, Flags `(0, 0)` | `filmGrainPresets` (`str`): `GRAIN_PRE_CUSTOM`, `GRAIN_PRE_8MM_50D`, `GRAIN_PRE_8MM_250D`, `GRAIN_PRE_8MM_500T`, `GRAIN_PRE_16MM_50D`, `GRAIN_PRE_16MM_250D`, `GRAIN_PRE_16MM_500T`, `GRAIN_PRE_16MM_Reversal`, `GRAIN_PRE_35MM_200T`, `GRAIN_PRE_35MM_400T`, `GRAIN_PRE_35MM_ReversalBW`. Verified live round-trip & grain delta (`0.00151`). |
| `RATIO` (Aspect Matte) | `com.blackmagicdesign.resolvefx.transform` | `"1.4"`, Flags `(0, 0)` | `isCrop` (`varint` `1`), `cropT` (`f64`), `cropB` (`f64`), `cropL` (`f64`), `cropR` (`f64`), `edgeSoftness` (`f64`). Verified pixel-exact pure black bars (`0.00` top/bottom, `110.29` center) for `2.39:1` (`cropT=cropB=0.1281`). |
