"""Edit instructions per model, distinct visual styles and coherent sequence catalogs."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from core import sessione
from generators.workflow import formatta_prompt_ideogram_edit

ROOT = Path(__file__).resolve().parents[1]


class EditRefinementTest(unittest.TestCase):
    def refine(self, model, answer, original="", changes="use the hat from image 2"):
        from events import rendering_logic
        sent, saved = {}, {}

        def fake_vlm(_image, system, user, _model, **_kwargs):
            sent.update(system=system, user=user)
            yield answer

        state = {"modello_immagine_attivo": model, "lingua_selezionata": "EN",
                 "edit_selected_images": [str(ROOT / "LICENSE"), str(ROOT / "update.bat")]}
        with patch.object(sessione, "carica_ultima_sessione", lambda: dict(state)), \
                patch.object(sessione, "salva_sessione", saved.update), \
                patch.object(rendering_logic.local_vlm, "genera_prompt_immagine", fake_vlm):
            rows = list(rendering_logic.avvia_affinamento_adattivo(original, changes, "vlm", "Edit"))
        return sent, saved["krea2_edit_instruction"], rows[-1]

    def test_ideogram_gets_plain_language(self):
        sent, saved, row = self.refine(
            "Ideogram 4.6 Edit", "Edit <Picture 1>: Add the hat from <Picture 2>.",
            original="Edit <Picture 1>: keep the coat")
        self.assertIn("Ideogram 4.6 Edit", sent["system"])
        self.assertNotIn("MiniMax", sent["system"])
        self.assertNotIn("<Picture", sent["system"] + sent["user"])
        self.assertIn("image 2 is the second reference image", sent["user"])
        self.assertEqual(saved, "Add the hat from image 2.")
        self.assertEqual(row[3], saved)

    def test_minimax_keeps_its_picture_tags(self):
        sent, saved, _ = self.refine("MiniMax H3 Image", "Edit <Picture 1>: add the hat from image 2.")
        self.assertIn("MiniMax H3", sent["system"])
        self.assertIn("<Picture 2> is the second reference image", sent["user"])
        self.assertEqual(saved, "Edit <Picture 1>: add the hat from <Picture 2>.")

    def test_plain_ideogram_prompt_is_unchanged(self):
        self.assertEqual(formatta_prompt_ideogram_edit("make image 1 red"), "make image 1 red")
        self.assertEqual(formatta_prompt_ideogram_edit(None), "")


class PresetContentTest(unittest.TestCase):
    def test_every_style_gives_concrete_visual_traits(self):
        seen = set()
        for name in json.loads((ROOT / "suggestions/style_catalog.json").read_text())["styles"]:
            text = (ROOT / f"suggestions/vision/{name}.txt").read_text(encoding="utf-8")
            style = text.split("SHARED VISUAL STYLE:")[1].split("STILL-IMAGE APPLICATION:")[0]
            for trait in ("Light:", "Color:", "Limits:"):
                self.assertIn(trait, style, name)
                line = next(l for l in style.splitlines() if l.startswith(trait))
                self.assertNotIn(line, seen, name)
                seen.add(line)

    def test_genre_catalogs_do_not_repeat_the_generic_characters(self):
        base = ROOT / "suggestions/sequence"
        generic = json.loads((base / "Default/characters.json").read_text(encoding="utf-8"))
        for path in base.glob("[0-9]*/characters.json"):
            people = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(people, path)
            self.assertFalse(set(people.values()) & set(generic.values()), path)


if __name__ == "__main__":
    unittest.main()
