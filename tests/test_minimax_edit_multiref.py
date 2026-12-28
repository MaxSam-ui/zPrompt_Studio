"""Unit tests for MiniMax H3 Image Edit multi-image (1-3) sequential selection,
natural IT/EN prompt reference mapping, and temporary gallery badges."""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MiniMaxEditMultiRefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.imgs = []
        for name in ("img_a.png", "img_b.png", "img_c.png", "img_d.png"):
            p = self.folder / name
            p.write_bytes(b"fake")
            self.imgs.append(str(p))

    def test_sequential_selection_toggle_and_compact_renumbering(self):
        from events.rendering_gallery_sync import toggle_edit_image_selection

        a, b, c, d = self.imgs
        sel = toggle_edit_image_selection([], a)
        self.assertEqual(sel, [a])

        sel = toggle_edit_image_selection(sel, b)
        self.assertEqual(sel, [a, b])

        sel = toggle_edit_image_selection(sel, c)
        self.assertEqual(sel, [a, b, c])

        # Clicking a 4th image replaces slot 3
        sel = toggle_edit_image_selection(sel, d)
        self.assertEqual(sel, [a, b, d])

        # Clicking an already-selected image removes it and compacts remaining slots
        sel = toggle_edit_image_selection(sel, a)
        self.assertEqual(sel, [b, d])

        # Upload mode (toggle_off_if_present=False) keeps existing selection intact
        sel_keep = toggle_edit_image_selection(sel, b, toggle_off_if_present=False)
        self.assertEqual(sel_keep, [b, d])

    def test_natural_italian_and_english_reference_normalization(self):
        from generators.workflow import formatta_prompt_minimax_edit, normalizza_riferimenti_minimax_edit

        out_2 = formatta_prompt_minimax_edit(
            "Metti alla donna dell'immagine 1 il vestito della foto 2",
            num_images=2,
        )
        self.assertEqual(out_2, "Edit <Picture 1>: Metti alla donna dell'<Picture 1> il vestito della <Picture 2>")

        out_3 = formatta_prompt_minimax_edit(
            "Transfer jacket from pic 2 onto person in img 1 and place in picture 3 background",
            num_images=3,
        )
        self.assertEqual(
            out_3,
            "Edit <Picture 1>: Transfer jacket from <Picture 2> onto person in <Picture 1> and place in <Picture 3> background",
        )

        # Does not invent <Picture 2> if only 1 image is selected
        out_1 = normalizza_riferimenti_minimax_edit("Use foto 1 and keep foto 2 text literal", num_images=1)
        self.assertIn("<Picture 1>", out_1)
        self.assertNotIn("<Picture 2>", out_1)

    def test_minimax_h3_edit_graph_binds_up_to_3_images(self):
        from generators.workflow import prepara_workflow_minimax_h3_edit

        wf_path = str(ROOT / "workflows" / "minimax_h3_edit_api.json")
        wf = prepara_workflow_minimax_h3_edit(
            wf_path,
            "base.png",
            "Put the red dress from immagine 2 on the woman in immagine 1 in the room of foto 3",
            steps=6,
            sampler_name="euler",
            scheduler="simple",
            seed=777,
            width=2048,
            height=2048,
            extra_ref_filenames=["dress.png", "room.png"],
        )
        self.assertEqual(wf["5"]["inputs"]["image"], "base.png")
        self.assertEqual(wf["21"]["inputs"]["image"], "dress.png")
        self.assertEqual(wf["22"]["inputs"]["image"], "room.png")
        self.assertEqual(wf["6"]["inputs"]["images.image_0"], ["5", 0])
        self.assertEqual(wf["6"]["inputs"]["images.image_1"], ["21", 0])
        self.assertEqual(wf["6"]["inputs"]["images.image_2"], ["22", 0])
        self.assertIn("<Picture 1>", wf["6"]["inputs"]["prompt"])
        self.assertIn("<Picture 2>", wf["6"]["inputs"]["prompt"])
        self.assertIn("<Picture 3>", wf["6"]["inputs"]["prompt"])
        self.assertEqual(wf["10"]["class_type"], "ManualSigmas")

    def test_gallery_html_shows_temporary_edit_numbers_instead_of_f_l(self):
        from utils.html_utils import compila_galleria_html

        a, b, c = self.imgs[:3]
        html_edit = compila_galleria_html([a, b, c], edit_selected_images=[b, a], edit_mode=True)
        self.assertNotIn("gallery-item-btn-frame-f", html_edit)
        self.assertNotIn("gallery-item-btn-frame-l", html_edit)
        self.assertIn("active-edit-1", html_edit)
        self.assertIn("active-edit-2", html_edit)
        self.assertNotIn("active-edit-3", html_edit)

        # Post-edit reset: no badges remain in Edit mode
        html_after = compila_galleria_html([a, b, c], edit_selected_images=[], edit_mode=True)
        self.assertNotIn("active-edit-1", html_after)
        self.assertNotIn("gallery-item-btn-frame-f", html_after)

        # Leaving Edit mode restores F / L buttons
        html_classic = compila_galleria_html([a, b, c], percorso_selezionato=a, edit_mode=False)
        self.assertIn("gallery-item-btn-frame-f", html_classic)
        self.assertIn("gallery-item-btn-frame-l", html_classic)
        self.assertNotIn("gallery-item-btn-edit-num", html_classic)


if __name__ == "__main__":
    unittest.main()
