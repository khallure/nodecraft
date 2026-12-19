"""Cross-platform DaVinci Resolve Studio 20.3.2+ Scripting API bridge.

Combines:
- Instant flicker-free `SetCDL` for live Exposure & Saturation on `BASE`.
- Instant flicker-free `SetNodeEnabled` for module bypass/toggles.
- Safe debounced `.drx` export -> lossless Protobuf merge -> `ApplyGradeFromDRX`
  that preserves every manual user node and cleans up temporary stills/sidecars.
- Actionable `GalleryClosedError` when Resolve's Gallery panel is collapsed.
- Native JPEG frame export via `Project.ExportCurrentFrameAsStill`.
"""

from __future__ import annotations

import os
import platform
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from nodecraft.engine.camera_detect import (
    CameraDetectionResult,
    detect_camera_profile_from_clip_properties,
)
from nodecraft.engine.dag_compiler import (
    DAG_SPACING_X,
    DAG_SPACING_Y,
    CompiledDag,
    DagSpec,
    merge_dag_into_drx,
)
from nodecraft.engine.drx_engine import (
    MANAGED_LABELS,
    NodeSpec,
    is_managed_label,
    merge_nodecraft_nodes,
    reset_nodecraft_nodes,
)
from nodecraft.engine.planner import build_base_spec, plan_node_specs, state_from_drx
from nodecraft.engine.state import BaseState, ColorManagementState, GradeState

CST_LABELS: frozenset[str] = frozenset({"CST IN", "CST OUT"})


class ResolveBridgeError(RuntimeError):
    """Base error for DaVinci Resolve bridge failures."""


class ResolveUnavailableError(ResolveBridgeError):
    """DaVinci Resolve Studio scripting instance cannot be reached."""


class NoActiveClipError(ResolveBridgeError):
    """No active project, timeline, or Color Page video clip under playhead."""


class GalleryClosedError(ResolveBridgeError):
    """ExportStills('drx') failed because Resolve's Gallery panel is collapsed."""


class ResolveOperationError(ResolveBridgeError):
    """Resolve returned False from an API mutation call."""


@dataclass(frozen=True)
class NodeInfo:
    """Single native Color Page node discovered via Resolve Scripting API."""

    index: int  # 1-based Resolve node index
    label: str
    tools: tuple[str, ...]
    is_managed: bool

    @property
    def display_label(self) -> str:
        return self.label if self.label else f"Node {self.index}"


@dataclass(frozen=True)
class ClipSnapshot:
    """Current active clip metadata and ordered native Color Page node strip."""

    project_name: str
    timeline_name: str
    clip_name: str
    nodes: tuple[NodeInfo, ...]

    @property
    def label_index_map(self) -> dict[str, int]:
        return {n.label: n.index for n in self.nodes if n.label}

    @property
    def managed_labels(self) -> list[str]:
        return [n.label for n in self.nodes if n.is_managed]

    @property
    def user_labels(self) -> list[str]:
        return [n.display_label for n in self.nodes if not n.is_managed]

    @property
    def strip_text(self) -> str:
        if not self.nodes:
            return "—"
        return " -> ".join(n.display_label for n in self.nodes)


def resolve_sdk_paths() -> tuple[Path, Path]:
    """Return OS-appropriate Resolve Scripting Modules dir and fusionscript library."""
    system = platform.system()
    if system == "Windows":
        program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        modules_dir = (
            program_data
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Support"
            / "Developer"
            / "Scripting"
            / "Modules"
        )
        lib_path = program_files / "Blackmagic Design" / "DaVinci Resolve" / "fusionscript.dll"
    elif system == "Darwin":
        modules_dir = Path(
            "/Library/Application Support/Blackmagic Design/DaVinci Resolve"
            "/Developer/Scripting/Modules"
        )
        lib_path = Path(
            "/Applications/DaVinci Resolve/DaVinci Resolve.app"
            "/Contents/Libraries/Fusion/fusionscript.so"
        )
    else:
        modules_dir = Path("/opt/resolve/Developer/Scripting/Modules")
        lib_path = Path("/opt/resolve/libs/Fusion/fusionscript.so")

    env_api = os.environ.get("RESOLVE_SCRIPT_API")
    if env_api:
        modules_dir = Path(env_api) / "Modules"

    env_lib = os.environ.get("RESOLVE_SCRIPT_LIB")
    if env_lib:
        lib_path = Path(env_lib)

    return modules_dir, lib_path


def load_resolve_module() -> Any:
    """Import official `DaVinciResolveScript` module across Windows/macOS/Linux."""
    modules_dir, lib_path = resolve_sdk_paths()
    if modules_dir.exists() and str(modules_dir) not in sys.path:
        sys.path.insert(0, str(modules_dir))
    if lib_path.exists():
        os.environ.setdefault("RESOLVE_SCRIPT_LIB", str(lib_path))
    import DaVinciResolveScript as dvr  # type: ignore[import-not-found]

    return dvr


class ResolveBridge:
    """Safe, cross-platform bridge to a live DaVinci Resolve Studio 20.3.2+ session."""

    def __init__(
        self,
        *,
        resolve_provider: Callable[[], Any] | None = None,
        grab_settle_s: float = 0.25,
        grab_retry_s: float = 0.45,
        apply_settle_s: float = 0.30,
    ) -> None:
        self._resolve_provider = resolve_provider
        self._dvr: Any = None
        self.resolve: Any = None
        self.grab_settle_s = grab_settle_s
        self.grab_retry_s = grab_retry_s
        self.apply_settle_s = apply_settle_s
        self.last_compiled_dag: CompiledDag | None = None

    def connect(self) -> bool:
        """Connect (or reconnect) to a live DaVinci Resolve Studio instance."""
        if self._resolve_provider is not None:
            self.resolve = self._resolve_provider()
            return self.resolve is not None

        try:
            if self._dvr is None:
                self._dvr = load_resolve_module()
            self.resolve = self._dvr.scriptapp("Resolve")
        except Exception as exc:
            self.resolve = None
            raise ResolveUnavailableError(
                f"Unable to load DaVinci Resolve Scripting API: {exc}"
            ) from exc
        return self.resolve is not None

    @property
    def is_connected(self) -> bool:
        return self.resolve is not None

    def version_string(self) -> str:
        if self.resolve is None and not self.connect():
            return ""
        try:
            return str(self.resolve.GetVersionString() or "")
        except Exception:
            return ""

    def get_active_handles(self) -> tuple[Any, Any, Any, Any]:
        """Return `(project, timeline, item, graph)` or raise a descriptive error."""
        if self.resolve is None and not self.connect():
            raise ResolveUnavailableError(
                "DaVinci Resolve Studio is not reachable. Open Resolve Studio and enable "
                "Preferences > System > General > External scripting using = Local."
            )
        try:
            pm = self.resolve.GetProjectManager()
            project = pm.GetCurrentProject() if pm else None
        except Exception as exc:
            self.resolve = None
            raise ResolveUnavailableError(f"Lost connection to DaVinci Resolve: {exc}") from exc

        if project is None:
            raise NoActiveClipError("No active DaVinci Resolve project is open.")
        timeline = project.GetCurrentTimeline()
        if timeline is None:
            raise NoActiveClipError("No active timeline in the current project.")
        item = timeline.GetCurrentVideoItem()
        if item is None:
            raise NoActiveClipError("Move the playhead over a clip on the Color page.")
        graph = item.GetNodeGraph()
        if graph is None:
            raise NoActiveClipError("Active timeline clip has no accessible node graph.")
        return project, timeline, item, graph

    def inspect_clip(self) -> ClipSnapshot:
        """Inspect active clip metadata and native node strip without touching Gallery."""
        project, timeline, item, graph = self.get_active_handles()
        count = int(graph.GetNumNodes() or 0)
        nodes: list[NodeInfo] = []
        for idx in range(1, count + 1):
            label = str(graph.GetNodeLabel(idx) or "")
            raw_tools = graph.GetToolsInNode(idx) or []
            tools = tuple(str(t) for t in raw_tools)
            nodes.append(
                NodeInfo(
                    index=idx,
                    label=label,
                    tools=tools,
                    is_managed=is_managed_label(label),
                )
            )
        return ClipSnapshot(
            project_name=str(project.GetName() or ""),
            timeline_name=str(timeline.GetName() or ""),
            clip_name=str(item.GetName() or ""),
            nodes=tuple(nodes),
        )

    def _export_drx_text_into(self, project: Any, timeline: Any, out_dir: Path) -> str:
        gallery = project.GetGallery()
        if gallery is None:
            raise ResolveOperationError("Resolve Gallery handle is unavailable.")
        album = gallery.GetCurrentStillAlbum()
        if album is None:
            albums = gallery.GetGalleryStillAlbums() or []
            if not albums:
                raise ResolveOperationError("No Gallery Still album available in this project.")
            album = albums[0]
            gallery.SetCurrentStillAlbum(album)

        still = timeline.GrabStill()
        if still is None:
            raise ResolveOperationError(
                "GrabStill() returned None. Switch Resolve to the Color page over a video clip."
            )

        ok = False
        try:
            for attempt in range(2):
                delay = self.grab_settle_s if attempt == 0 else self.grab_retry_s
                if delay > 0:
                    time.sleep(delay)
                ok = bool(album.ExportStills([still], str(out_dir), "nc_sync", "drx"))
                if ok:
                    break
        finally:
            try:
                album.DeleteStills([still])
            except Exception:
                pass

        if not ok:
            raise GalleryClosedError(
                "Resolve ExportStills('drx') returned False. Open the Gallery panel "
                "(top-left of the Color page) to enable native .drx node syncing."
            )

        drx_files = sorted(
            out_dir.glob("nc_sync*.drx"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not drx_files:
            raise ResolveOperationError("ExportStills succeeded but produced no .drx file.")
        return drx_files[0].read_text(encoding="utf-8")

    def export_clip_drx(self) -> str:
        """Export the active clip's live `.drx` XML and clean up temp still + sidecars."""
        project, timeline, _item, _graph = self.get_active_handles()
        with tempfile.TemporaryDirectory(prefix="nodecraft_sync_") as tmp:
            return self._export_drx_text_into(project, timeline, Path(tmp))

    def apply_specs(
        self,
        specs: list[NodeSpec],
        *,
        keep_missing_managed: bool = False,
    ) -> ClipSnapshot:
        """Safely export -> merge native NodeSpecs -> ApplyGradeFromDRX -> re-inspect."""
        project, timeline, item, _graph = self.get_active_handles()
        with tempfile.TemporaryDirectory(prefix="nodecraft_apply_") as tmp:
            tmp_dir = Path(tmp)
            src_xml = self._export_drx_text_into(project, timeline, tmp_dir)
            merged_xml, _summary = merge_nodecraft_nodes(
                src_xml,
                specs,
                keep_missing_managed=keep_missing_managed,
            )
            merged_path = tmp_dir / "nodecraft_merged.drx"
            merged_path.write_text(merged_xml, encoding="utf-8")

            graph = item.GetNodeGraph()
            if graph is None or not graph.ApplyGradeFromDRX(str(merged_path), 0):
                raise ResolveOperationError("ApplyGradeFromDRX returned False.")

        if self.apply_settle_s > 0:
            time.sleep(self.apply_settle_s)
        return self.inspect_clip()

    def apply_state(
        self,
        state: GradeState,
        *,
        include_neutral_backbone: bool = False,
        preserve_disabled_labels: set[str] | None = None,
    ) -> ClipSnapshot:
        """Plan minimal native nodes for `state` and merge into the active clip."""
        specs = plan_node_specs(
            state,
            include_neutral_backbone=include_neutral_backbone,
            preserve_disabled_labels=preserve_disabled_labels or (),
        )
        return self.apply_specs(specs, keep_missing_managed=False)

    def apply_dag(
        self,
        dag: DagSpec,
        *,
        preserve_user_nodes: bool = True,
        auto_layout: bool = True,
        auto_prefix_managed: bool = True,
        spacing_x: int = DAG_SPACING_X,
        spacing_y: int = DAG_SPACING_Y,
        validate: bool = True,
    ) -> ClipSnapshot:
        """Compile a declarative `DagSpec`, merge into active clip `.drx`, and apply cleanly."""
        project, timeline, item, _graph = self.get_active_handles()
        with tempfile.TemporaryDirectory(prefix="nodecraft_dag_") as tmp:
            tmp_dir = Path(tmp)
            src_xml = self._export_drx_text_into(project, timeline, tmp_dir)
            compiled = merge_dag_into_drx(
                src_xml,
                dag,
                preserve_user_nodes=preserve_user_nodes,
                auto_layout=auto_layout,
                auto_prefix_managed=auto_prefix_managed,
                spacing_x=spacing_x,
                spacing_y=spacing_y,
                validate=validate,
            )
            merged_path = (tmp_dir / "nodecraft_dag.drx").resolve()
            merged_path.write_text(compiled.drx_xml, encoding="utf-8")

            graph = item.GetNodeGraph()
            if graph is None or not graph.ApplyGradeFromDRX(str(merged_path), 0):
                raise ResolveOperationError("ApplyGradeFromDRX returned False while applying DAG.")

            if compiled.live_trims:
                try:
                    self._apply_live_trims(item, compiled)
                except Exception as exc:
                    self.last_compiled_dag = None
                    original = tmp_dir / "before_match.drx"
                    original.write_text(src_xml, encoding="utf-8")
                    try:
                        restored = item.GetNodeGraph().ApplyGradeFromDRX(str(original), 0)
                    except Exception as restore_error:
                        raise ResolveOperationError(
                            f"Portrait adjustment failed. Restore error: {restore_error}"
                        ) from exc
                    if not restored:
                        raise ResolveOperationError(
                            "Portrait adjustment failed. Resolve could not restore the previous grade."
                        ) from exc
                    raise ResolveOperationError(f"Previous grade restored. {exc}") from exc
            self.last_compiled_dag = compiled

        if self.apply_settle_s > 0:
            time.sleep(self.apply_settle_s)
        return self.inspect_clip()

    def _apply_live_trims(self, item: Any, compiled: CompiledDag) -> None:
        """Resolve may reorder branches on import. Bind by label on the original item."""
        if self.apply_settle_s > 0:
            time.sleep(self.apply_settle_s)
        graph = item.GetNodeGraph()
        count = int(graph.GetNumNodes() or 0)
        if count != compiled.total_nodes:
            raise ResolveOperationError("The imported graph has an unexpected node count.")
        labels = [str(graph.GetNodeLabel(i) or "") for i in range(1, count + 1)]
        if any(labels.count(label) != 1 for label in compiled.live_trims):
            raise ResolveOperationError("A portrait control is missing or duplicated.")
        for label, trim in compiled.live_trims.items():
            index = labels.index(label) + 1
            if graph.GetNodeLabel(index) != label or not item.SetCDL(trim.parameters(index)):
                raise ResolveOperationError(f"Could not adjust {label}.")

    def set_base_cdl_live(
        self,
        exposure_ev: float,
        saturation: float,
        *,
        state_for_bootstrap: GradeState | None = None,
    ) -> ClipSnapshot:
        """Apply live flicker-free CDL Exposure & Saturation on native `BASE` node.

        All 5 Resolve SetCDL keys (`NodeIndex`, `Slope`, `Offset`, `Power`,
        `Saturation`) are always supplied. If `BASE` does not yet exist on the
        clip, it is inserted once via safe `.drx` merge before calling `SetCDL`.
        """
        snapshot = self.inspect_clip()
        idx_map = snapshot.label_index_map
        if "BASE" not in idx_map:
            if state_for_bootstrap is not None:
                snapshot = self.apply_state(state_for_bootstrap, include_neutral_backbone=False)
            else:
                base_spec = build_base_spec(
                    BaseState(exposure_ev=exposure_ev, saturation=saturation)
                )
                snapshot = self.apply_specs([base_spec], keep_missing_managed=True)
            idx_map = snapshot.label_index_map
            if "BASE" not in idx_map:
                base_spec = build_base_spec(
                    BaseState(exposure_ev=exposure_ev, saturation=saturation)
                )
                snapshot = self.apply_specs([base_spec], keep_missing_managed=True)
                idx_map = snapshot.label_index_map

        base_idx = idx_map["BASE"]
        base = BaseState(exposure_ev=exposure_ev, saturation=saturation).clamped()
        gain = base.slope_gain()
        _proj, _tl, item, _graph = self.get_active_handles()
        ok = item.SetCDL(
            {
                "NodeIndex": str(base_idx),
                "Slope": f"{gain:.4f} {gain:.4f} {gain:.4f}",
                "Offset": "0.0 0.0 0.0",
                "Power": "1.0 1.0 1.0",
                "Saturation": f"{base.saturation:.4f}",
            }
        )
        if not ok:
            raise ResolveOperationError(f"SetCDL returned False on BASE node {base_idx}.")
        return snapshot

    def set_module_enabled_live(
        self,
        label: str,
        enabled: bool,
        *,
        state_for_insert: GradeState | None = None,
        preserve_disabled_labels: set[str] | None = None,
    ) -> ClipSnapshot:
        """Toggle an existing native module instantaneously via `SetNodeEnabled`.

        If the node does not yet exist and `enabled=True`, performs one adaptive
        `.drx` merge to instantiate it in strict `MANAGED_ORDER`.
        """
        snapshot = self.inspect_clip()
        idx_map = snapshot.label_index_map
        if label in idx_map:
            _proj, _tl, _item, graph = self.get_active_handles()
            if not graph.SetNodeEnabled(idx_map[label], bool(enabled)):
                raise ResolveOperationError(f"SetNodeEnabled failed for '{label}'.")
            return snapshot

        if enabled and state_for_insert is not None:
            return self.apply_state(
                state_for_insert,
                preserve_disabled_labels=preserve_disabled_labels,
            )
        return snapshot

    def reset_nodecraft(self) -> ClipSnapshot:
        """Remove all Nodecraft-managed nodes while preserving all manual user nodes."""
        project, timeline, item, _graph = self.get_active_handles()
        with tempfile.TemporaryDirectory(prefix="nodecraft_reset_") as tmp:
            tmp_dir = Path(tmp)
            src_xml = self._export_drx_text_into(project, timeline, tmp_dir)
            reset_xml, _summary = reset_nodecraft_nodes(src_xml)
            out_path = tmp_dir / "nodecraft_reset.drx"
            out_path.write_text(reset_xml, encoding="utf-8")

            graph = item.GetNodeGraph()
            if graph is None or not graph.ApplyGradeFromDRX(str(out_path), 0):
                raise ResolveOperationError("ApplyGradeFromDRX failed during Nodecraft reset.")

        if self.apply_settle_s > 0:
            time.sleep(self.apply_settle_s)
        return self.inspect_clip()

    def read_clip_grade_state(self) -> tuple[ClipSnapshot, GradeState]:
        """Export active clip `.drx` and decode existing Nodecraft node parameters."""
        snapshot = self.inspect_clip()
        xml = self.export_clip_drx()
        return snapshot, state_from_drx(xml)

    def export_current_frame_jpeg(self, destination: Path) -> Path:
        """Export the current Color Page frame as a JPEG still via official Resolve API."""
        project, _tl, _item, _graph = self.get_active_handles()
        target = Path(destination)
        if target.suffix.lower() not in (".jpg", ".jpeg"):
            target = target.with_suffix(".jpg")
        target.parent.mkdir(parents=True, exist_ok=True)

        ok = bool(project.ExportCurrentFrameAsStill(str(target)))
        if not ok:
            raise ResolveOperationError(
                f"ExportCurrentFrameAsStill returned False for '{target.name}'."
            )
        if not target.is_file() or target.stat().st_size == 0:
            raise ResolveOperationError(
                f"Resolve reported success but no non-empty JPEG was written at '{target}'."
            )
        return target

    def capture_current_frame_image(self) -> tuple[ClipSnapshot, Any]:
        """Capture the active Color Page frame into an RGB `PIL.Image` and clean up temp file."""
        from PIL import Image

        snapshot = self.inspect_clip()
        with tempfile.TemporaryDirectory(prefix="nodecraft_frame_") as tmp:
            jpg_path = self.export_current_frame_jpeg(Path(tmp) / "live_frame.jpg")
            with Image.open(jpg_path) as img:
                rgb = img.convert("RGB")
                rgb.load()
        return snapshot, rgb

    def set_nodecraft_bypass(
        self,
        bypass: bool,
        *,
        restore_enabled_map: dict[str, bool] | None = None,
        exclude_labels: Iterable[str] = (),
    ) -> tuple[ClipSnapshot, list[str]]:
        """Instantly toggle bypass across ONLY Nodecraft-managed nodes via `SetNodeEnabled`.

        Manual user nodes (and any labels listed in `exclude_labels`) are never touched.
        """
        excluded = frozenset(exclude_labels)
        snapshot = self.inspect_clip()
        managed = [n for n in snapshot.nodes if n.is_managed and n.label not in excluded]
        if not managed:
            return snapshot, []

        _proj, _tl, _item, graph = self.get_active_handles()
        affected: list[str] = []
        for node in managed:
            desired = False if bypass else bool(
                restore_enabled_map.get(node.label, True) if restore_enabled_map else True
            )
            if not graph.SetNodeEnabled(node.index, desired):
                raise ResolveOperationError(
                    f"SetNodeEnabled({node.index}, {desired}) failed for '{node.label}'."
                )
            affected.append(node.label)
        return snapshot, affected

    def detect_active_clip_camera(self) -> CameraDetectionResult:
        """Inspect active clip MediaPool properties and source file metadata for LOG."""
        try:
            _proj, _tl, item, _graph = self.get_active_handles()
        except ResolveBridgeError:
            return CameraDetectionResult()

        if not hasattr(item, "GetMediaPoolItem"):
            return CameraDetectionResult()
        try:
            mpi = item.GetMediaPoolItem()
            if mpi is None or not hasattr(mpi, "GetClipProperty"):
                return CameraDetectionResult()
            props = mpi.GetClipProperty()
        except Exception:
            return CameraDetectionResult()

        return detect_camera_profile_from_clip_properties(
            props if isinstance(props, dict) else None
        )

    def capture_before_after_frames(
        self,
        *,
        restore_enabled_map: dict[str, bool] | None = None,
        settle_s: float = 0.18,
        exclude_labels: Iterable[str] = (),
    ) -> tuple[ClipSnapshot, Any, Any]:
        """Capture `(snapshot, before_pil, after_pil)` from the live Color Page clip.

        Temporarily bypasses ONLY Nodecraft-managed nodes via flicker-free
        `SetNodeEnabled` to capture the clean `before` frame, then restores
        all Nodecraft node states cleanly inside `finally`.
        """
        snapshot, after_img = self.capture_current_frame_image()
        if not snapshot.managed_labels:
            return snapshot, after_img.copy(), after_img

        self.set_nodecraft_bypass(True, exclude_labels=exclude_labels)
        try:
            if settle_s > 0:
                time.sleep(settle_s)
            _snap2, before_img = self.capture_current_frame_image()
        finally:
            self.set_nodecraft_bypass(
                False,
                restore_enabled_map=restore_enabled_map,
                exclude_labels=exclude_labels,
            )
            if settle_s > 0:
                time.sleep(min(0.10, settle_s))
        return snapshot, before_img, after_img

    def capture_source_frame_for_matching(
        self,
        *,
        bypass_existing_nodecraft: bool = True,
        restore_enabled_map: dict[str, bool] | None = None,
        settle_s: float = 0.18,
        preserve_cst: bool = True,
        required_cm: ColorManagementState | None = None,
    ) -> tuple[ClipSnapshot, Any]:
        """Capture the active clip frame for Reference Matching.

        When `preserve_cst=True` (default), keeps `CST IN` and `CST OUT` active
        (and inserts them cleanly if `required_cm` requires LOG CST conversion)
        so matching compares Display-Referred Rec.709 frames rather than flat LOG.
        """
        snapshot = self.inspect_clip()
        if not preserve_cst:
            if not bypass_existing_nodecraft or not snapshot.managed_labels:
                return self.capture_current_frame_image()

            self.set_nodecraft_bypass(True)
            try:
                if settle_s > 0:
                    time.sleep(settle_s)
                _snap2, src_img = self.capture_current_frame_image()
            finally:
                self.set_nodecraft_bypass(False, restore_enabled_map=restore_enabled_map)
            return snapshot, src_img

        cst_changed = False
        if required_cm is not None and required_cm.needs_cst_in():
            cm = required_cm.clamped()
            idx_map = snapshot.label_index_map
            missing_in = "CST IN" not in idx_map
            missing_out = cm.output_cst_enabled and ("CST OUT" not in idx_map)
            if missing_in or missing_out:
                cst_specs = [
                    sp
                    for sp in plan_node_specs(
                        GradeState(color_management=cm),
                        include_neutral_backbone=False,
                    )
                    if sp.label in CST_LABELS
                ]
                if cst_specs:
                    snapshot = self.apply_specs(cst_specs, keep_missing_managed=True)
                    cst_changed = True

        idx_map = snapshot.label_index_map
        _proj, _tl, _item, graph = self.get_active_handles()
        if "CST IN" in idx_map and (required_cm is None or required_cm.needs_cst_in()):
            if not graph.SetNodeEnabled(idx_map["CST IN"], True):
                raise ResolveOperationError("SetNodeEnabled failed for 'CST IN'.")
            cst_changed = True
        if "CST OUT" in idx_map and (required_cm is None or required_cm.output_cst_enabled):
            if not graph.SetNodeEnabled(idx_map["CST OUT"], True):
                raise ResolveOperationError("SetNodeEnabled failed for 'CST OUT'.")
            cst_changed = True

        if not bypass_existing_nodecraft:
            if cst_changed and settle_s > 0:
                time.sleep(settle_s)
            _snap2, src_img = self.capture_current_frame_image()
            return snapshot, src_img

        _snap_pre, affected = self.set_nodecraft_bypass(
            True,
            exclude_labels=CST_LABELS,
        )
        if not affected:
            if cst_changed and settle_s > 0:
                time.sleep(settle_s)
            _snap2, src_img = self.capture_current_frame_image()
            return snapshot, src_img

        try:
            if settle_s > 0:
                time.sleep(settle_s)
            _snap2, src_img = self.capture_current_frame_image()
        finally:
            self.set_nodecraft_bypass(False, restore_enabled_map=restore_enabled_map)
        return snapshot, src_img
