"""Content selection, native graph layout and live portrait controls."""
from __future__ import annotations

import os
import unittest
from dataclasses import replace
from unittest.mock import Mock

import numpy as np
from PIL import Image

import _bootstrap  # noqa: F401
from nodecraft.engine.dag_compiler import (
    DagNode, DagSpec, DagValidationError, compute_dag_layout, merge_dag_into_drx,
)
from nodecraft.engine.dag_matcher import (
    compile_plan_to_dag, compute_damped_residual_match, rescale_dag_match, synthesize_dag_match,
)
from nodecraft.engine.resolve_bridge import ResolveOperationError
from nodecraft.engine.state import ColorManagementState
from test_dag_matcher import BASELINE_V13_DRX, _build_mock_live_bridge

CM = ColorManagementState(input_profile="panasonic_vlog", output_cst_enabled=True)


def _frames() -> tuple[Image.Image, Image.Image]:
    src = np.full((96, 144, 3), [184, 201, 215], dtype=np.uint8)
    src[:30] = [54, 92, 42]
    src[30:39] = [226, 228, 229]
    src[48:74, 45:99] = [137, 115, 96]
    ref = np.full_like(src, [38, 31, 29])
    ref[:33] = [152, 103, 77]
    ref[33:45] = [224, 181, 110]
    return Image.fromarray(src), Image.fromarray(ref)


class PortraitMatchTests(unittest.TestCase):
    def setUp(self):
        self.source, self.reference = _frames()

    def match(self, **kwargs):
        return synthesize_dag_match(self.source, self.reference, base_color_management=CM, **kwargs)

    def test_routes_by_content_and_keeps_controls_in_five_columns(self):
        golden = self.match()
        self.assertIn("Golden", golden.diagnostics.topology_tag)
        self.assertEqual(len(golden.dag.nodes), 20)
        grid = compute_dag_layout(golden.dag)
        self.assertEqual(len({x for x, _ in grid.values()}), 5)
        self.assertEqual(len(set(grid.values())), len(golden.dag.nodes))
        self.assertEqual([n.label for n in golden.dag.nodes[:3]], ["CST IN", "BASE", "TONE"])
        self.assertEqual(golden.dag.nodes[-1].label, "CST OUT")
        self.reference.paste((206, 211, 135), (0, 33, 144, 45))
        daylight = self.match()
        self.assertIn("Daylight", daylight.diagnostics.topology_tag)
        self.assertNotIn("channels", {n.key for n in daylight.dag.nodes})
        self.assertFalse(any(n.live_trim for n in daylight.dag.nodes))
        self.source.paste((177, 176, 175), (0, 39, 144, 96))
        self.source.paste((137, 115, 96), (45, 48, 99, 74))
        reduced = self.match()
        self.assertIsNotNone(reduced.plan.portrait_light)
        self.assertNotIn("sky", {n.key for n in reduced.dag.nodes})
        self.assertNotIn("extract", {n.key for n in reduced.dag.nodes})

    def test_general_matcher_retained_when_ineligible(self):
        for option in ({"adaptive_portrait": False}, {"skin_protect": 0}, {"topology_mode": "minimal"}):
            self.assertIsNone(self.match(**option).plan.portrait_light)
        self.assertIsNone(synthesize_dag_match(self.source, self.reference).plan.portrait_light)
        self.assertIsNone(synthesize_dag_match(self.source, self.source,
                                              base_color_management=CM).plan.portrait_light)
        self.source.paste((110, 110, 110), (45, 48, 99, 74))
        self.assertIsNone(self.match().plan.portrait_light)
        self.source = Image.new("RGB", (64, 64))
        self.assertIsNone(self.match().plan.portrait_light)

    def test_strength_and_background_only_refinement(self):
        match = self.match()
        weak = rescale_dag_match(match, 0.35)
        neutral = rescale_dag_match(match, 0)
        self.assertEqual(neutral.diagnostics.planned_nodes, ("CST IN", "BASE", "CST OUT"))
        self.assertFalse(any(n.live_trim for n in neutral.dag.nodes))
        self.assertLess(weak.plan.skin_key_gain, match.plan.skin_key_gain)
        self.assertEqual(rescale_dag_match(weak, 0.75).dag, match.dag)
        self.assertEqual(compile_plan_to_dag(match.full_plan)[0], rescale_dag_match(match, 1).dag)
        rec = rescale_dag_match(match, 0.75, base_color_management=ColorManagementState())
        self.assertIsNone(rec.plan.portrait_light)
        self.assertNotIn("CST IN", rec.diagnostics.planned_nodes)
        controls = {n.key: n for n in match.dag.nodes}
        self.assertAlmostEqual(next(iter(controls["skin"].float_params.values())), 0.73)
        refined = compute_damped_residual_match(match, match.source_dna, match.reference_dna)
        changed = [a.key for a, b in zip(match.dag.nodes, refined.dag.nodes) if a != b]
        self.assertEqual(changed, ["density"])

    def test_grid_rejects_collision_and_incomplete_cells(self):
        graph = self.match().dag
        for cell in (None, graph.nodes[1].grid_cell):
            node = replace(graph.nodes[0], grid_cell=cell)
            with self.assertRaises(DagValidationError):
                compute_dag_layout(replace(graph, nodes=(node, *graph.nodes[1:])))

    def test_panel_switch_and_apply_payload(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from nodecraft.ui.match_panel import MatchToolsPanel

        app = QApplication.instance() or QApplication([])
        panel = MatchToolsPanel(grab_source_cb=Mock(), grab_live_frame_cb=Mock(),
                                grab_before_after_cb=Mock(), get_color_mgmt_cb=lambda: CM)
        panel.set_source_image(self.source)
        panel.set_reference_image(self.reference)
        self.assertTrue(panel.portrait_check.isChecked())
        self.assertIsNotNone(panel.run_analysis().plan.portrait_light)
        panel.portrait_check.setChecked(False)
        self.assertIsNone(panel.current_dag_match().plan.portrait_light)
        payloads = []
        panel.refine_dag_requested.connect(payloads.append)
        panel.apply_current_match()
        self.assertFalse(payloads[0]["adaptive_portrait"])
        panel.set_match_mode("serial")
        self.assertFalse(panel.portrait_check.isEnabled())
        panel.close()
        app.processEvents()

    @unittest.skipUnless(BASELINE_V13_DRX.is_file(), "Requires the local Resolve export")
    def test_reopened_panel_reads_existing_transforms_before_matching(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from nodecraft.ui.main_window import NodecraftMainWindow

        app = QApplication.instance() or QApplication([])
        graph = merge_dag_into_drx(BASELINE_V13_DRX.read_text(encoding="utf-8"), self.match().dag)
        bridge, mock_graph = _build_mock_live_bridge(graph.drx_xml, {0: self.source})
        panel = NodecraftMainWindow(bridge=bridge, connect_on_start=True)
        self.assertFalse(panel.state.color_management.is_active())
        panel._grab_source_frame_for_match()
        self.assertEqual(panel.state.color_management, CM)
        self.assertFalse(panel._drx_timer.isActive())
        self.assertEqual(mock_graph.apply_count, 0)
        panel.close()
        app.processEvents()

    @unittest.skipUnless(BASELINE_V13_DRX.is_file(), "Requires the local Resolve export")
    def test_reordered_controls_and_rollback_preserve_manual_grade(self):
        # The bridge mock validates every import, including the rollback, as a compiled graph.
        manual = DagSpec((DagNode("user", "Manual", managed=False),), (), ("user",), "user")
        xml = merge_dag_into_drx(BASELINE_V13_DRX.read_text(encoding="utf-8"), manual,
                                 preserve_user_nodes=False).drx_xml
        dag = self.match().dag
        compiled = merge_dag_into_drx(xml, dag)
        self.assertEqual(compiled.user_node_labels, ("Manual",))
        for fail in (False, True):
            bridge, graph = _build_mock_live_bridge(xml, {0: self.source})
            item = bridge.get_active_handles()[2]
            seen = []

            def record(params):
                self.assertEqual(set(params), {"NodeIndex", "Slope", "Offset", "Power", "Saturation"})
                seen.append(graph.GetNodeLabel(int(params["NodeIndex"])))
                return not fail

            item.SetCDL = record
            graph._on_apply = lambda *_: graph.labels.reverse()
            if fail:
                with self.assertRaisesRegex(ResolveOperationError, "Previous grade restored"):
                    bridge.apply_dag(dag)
                self.assertEqual(graph.applied_xmls[-1], xml)
                self.assertIsNone(bridge.last_compiled_dag)
            else:
                snapshot = bridge.apply_dag(dag)
                self.assertEqual(snapshot.user_labels, ["Manual"])
                self.assertCountEqual(seen, ("NC:Subject light", "NC:Sunlit skin", "NC:RGB light"))
            self.assertNotIn("Manual", seen)
