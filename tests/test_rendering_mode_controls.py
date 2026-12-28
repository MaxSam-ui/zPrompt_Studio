import json
import re
import unittest
from pathlib import Path

from core import lingua
from events.rendering_ui_sync import gestisci_cambio_modalita
from utils import js_helpers

ROOT = Path(__file__).resolve().parents[1]


class RenderingModeControlsTests(unittest.TestCase):
    def test_sequence_controls_stay_mounted_in_every_mode(self):
        # visible=False would remove them, and Gradio may then miss the next "show".
        for mode, shown in (("Classica (1 Immagine)", False), ("Storyboard", False),
                            ("Modifica Immagine (Edit)", False), ("Sequenza Immagini AI", True)):
            updates = gestisci_cambio_modalita(mode, "Z-Image Turbo")
            row, catalog = updates[-4], updates[-1]
            self.assertNotIn("visible", row, mode)
            self.assertEqual(row["elem_classes"], [] if shown else ["studio-hidden"], mode)
            self.assertEqual(catalog["visible"], True if shown else "hidden", mode)

    def test_every_named_button_has_a_text_in_every_language(self):
        script = js_helpers.genera_script_nomi_pulsanti()
        self.assertNotRegex(script, r"__[A-Z_]+__")
        texts = json.loads(re.search(r"const texts = (.*);", script).group(1))
        self.assertEqual(set(texts), set(lingua.LINGUE))
        for code, names in texts.items():
            self.assertTrue(all(names.values()), code)
        self.assertNotIn("__BUTTON_NAMES_PLACEHOLDER__", js_helpers.genera_script_inizializzazione())

    def test_reset_button_keeps_the_id_the_confirmation_looks_for(self):
        self.assertIn('elem_id="studio-hard-reset"', (ROOT / "ui/barra_superiore.py").read_text(encoding="utf-8"))
        self.assertIn("#studio-hard-reset", js_helpers.genera_script_nomi_pulsanti())


if __name__ == "__main__":
    unittest.main()
