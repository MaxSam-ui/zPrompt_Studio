"""Unit tests for Ideogram 4.6 T2I/Edit integration and Flux.2 Klein removal."""
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Ideogram46IntegrationTest(unittest.TestCase):
    def test_flux2_removed_from_registry_and_dashboard(self):
        from core import workflow_registry
        from ui import tab_log

        gen_models = workflow_registry.elenca_modelli_immagine()
        edit_models = workflow_registry.elenca_modelli_edit_immagine()
        self.assertNotIn("Flux.2 Klein", gen_models)
        self.assertIn("Ideogram 4.6", gen_models)
        self.assertIn("MiniMax H3 Image", edit_models)
        self.assertIn("Ideogram 4.6 Edit", edit_models)

        wf_map = tab_log.ottieni_mappa_workflow_attivi()
        self.assertNotIn("Flux.2 Klein", wf_map)
        self.assertIn("Ideogram 4.6", wf_map)
        self.assertIn("Ideogram 4.6 Edit", wf_map)
        self.assertFalse((ROOT / "workflows" / "flux2_klein_api.json").exists())
        self.assertFalse((ROOT / "workflows" / "flux2_klein_api.profile.json").exists())

    def test_ideogram46_edit_single_uses_snapback_and_multi_chains_references(self):
        from generators import workflow

        wf_path = str(ROOT / "workflows" / "ideogram_4.6_edit_api.json")

        # Single image -> Snapback enabled
        g1 = workflow.prepara_workflow_ideogram46_edit(
            wf_path,
            input_filename="img1.png",
            prompt_testo="Change the hat to red",
            steps=12,
            seed=42,
            width=1024,
            height=1024,
        )
        self.assertEqual(g1["5"]["inputs"]["images.image1"], ["15", 0])
        self.assertNotIn("images.image2", g1["5"]["inputs"])
        self.assertEqual(g1["9"]["inputs"]["images"], ["18", 0])
        self.assertEqual(g1["18"]["class_type"], "Ideogram46Snapback")

        # Multi-image (3 refs) -> 3 ReferenceLatent chained, Snapback bypassed
        g3 = workflow.prepara_workflow_ideogram46_edit(
            wf_path,
            input_filename="img1.png",
            extra_ref_filenames=["img2.png", "img3.png"],
            prompt_testo="Combine subject from image 1 with jacket from image 2 in scene from image 3",
            steps=12,
            seed=42,
            width=1024,
            height=1024,
        )
        self.assertEqual(g3["5"]["inputs"]["images.image1"], ["15", 0])
        self.assertIn("images.image2", g3["5"]["inputs"])
        self.assertIn("images.image3", g3["5"]["inputs"])
        self.assertEqual(g3["9"]["inputs"]["images"], ["13", 0])
        ref_nodes = [n for n in g3.values() if n.get("class_type") == "ReferenceLatent"]
        self.assertEqual(len(ref_nodes), 3)


if __name__ == "__main__":
    unittest.main()
