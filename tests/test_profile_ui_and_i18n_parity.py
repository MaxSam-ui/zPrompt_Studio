import ast
import json
import re
import tempfile
import types
import unittest
from pathlib import Path

from core.workflow_profiles import read_profile_capabilities

ROOT = Path(__file__).resolve().parents[1]


def _flatten_json(data, prefix=""):
    flat = {}
    for key, value in data.items():
        full = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten_json(value, full))
        else:
            flat[full] = value
    return flat


def _extract_placeholders(text):
    if not isinstance(text, str):
        return set()
    return set(re.findall(r"\{([a-zA-Z0-9_]+)\}", text))


def _load_function(rel_path, name, env):
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(rel_path), "exec"), env)
    return env[name]


class ProfileCapabilitiesAndI18nParityTests(unittest.TestCase):
    def test_read_profile_capabilities_honors_custom_override_and_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "video_api.json"
            wf.write_text("{}", encoding="utf-8")

            # Missing profile falls back to permissive defaults
            caps_missing = read_profile_capabilities(wf)
            self.assertTrue(caps_missing["text_to_video"])
            self.assertTrue(caps_missing["custom_lora"])

            # Base profile disables custom_lora
            base_profile = Path(tmp) / "video_api.profile.json"
            base_profile.write_text(
                json.dumps({"capabilities": {"text_to_video": True, "custom_lora": False}}),
                encoding="utf-8",
            )
            caps_base = read_profile_capabilities(wf)
            self.assertTrue(caps_base["text_to_video"])
            self.assertFalse(caps_base["custom_lora"])

            # custom/ override takes precedence over base profile
            custom_dir = Path(tmp) / "custom"
            custom_dir.mkdir()
            (custom_dir / "video_api.profile.json").write_text(
                json.dumps({"capabilities": {"text_to_video": False, "custom_lora": True}}),
                encoding="utf-8",
            )
            caps_custom = read_profile_capabilities(wf)
            self.assertFalse(caps_custom["text_to_video"])
            self.assertTrue(caps_custom["custom_lora"])

            # Corrupt custom profile falls back safely without raising
            (custom_dir / "video_api.profile.json").write_text("{not valid json", encoding="utf-8")
            caps_corrupt = read_profile_capabilities(wf)
            self.assertTrue(caps_corrupt["text_to_video"])
            self.assertTrue(caps_corrupt["custom_lora"])

    def test_video_model_switch_updates_controls_from_profile_capabilities(self):
        saved = {"solo_testo_video_attivo": True}
        caps_by_model = {
            "MiniMax H3": {"text_to_video": False, "custom_lora": False},
            "LTX-Video 2.5": {"text_to_video": True, "custom_lora": True},
        }
        env = {
            "gr": types.SimpleNamespace(update=lambda **kw: kw),
            "sessione": types.SimpleNamespace(
                salva_sessione=saved.update,
                carica_ultima_sessione=lambda: dict(saved),
            ),
            "workflow_registry": types.SimpleNamespace(
                ottieni_lora_disponibili_video=lambda m: ["-"],
                normalizza_lora_per_scelte=lambda v, choices: v if v in choices else "-",
                ottieni_capabilities_video=lambda m: dict(caps_by_model[m]),
            ),
        }
        fn = _load_function("events/eventi_video_generazione.py", "gestisci_cambio_modello_video", env)

        updates_minimax = fn("MiniMax H3")
        self.assertEqual(len(updates_minimax), 13)
        self.assertEqual(updates_minimax[11], {"visible": False})
        self.assertEqual(updates_minimax[12], {"value": False, "interactive": False})
        self.assertFalse(saved["solo_testo_video_attivo"])

        updates_ltx = fn("LTX-Video 2.5")
        self.assertEqual(len(updates_ltx), 13)
        self.assertEqual(updates_ltx[11], {"visible": True})
        self.assertEqual(updates_ltx[12], {"interactive": True})

    def test_i18n_it_and_en_have_exact_key_and_placeholder_parity(self):
        it_flat = _flatten_json(json.loads((ROOT / "languages/it.json").read_text(encoding="utf-8")))
        en_flat = _flatten_json(json.loads((ROOT / "languages/en.json").read_text(encoding="utf-8")))

        self.assertEqual(set(it_flat), set(en_flat))

        mismatched = {}
        for key in sorted(it_flat):
            ph_it = _extract_placeholders(it_flat[key])
            ph_en = _extract_placeholders(en_flat[key])
            if ph_it != ph_en:
                mismatched[key] = (sorted(ph_it), sorted(ph_en))
        self.assertEqual(mismatched, {}, f"Placeholder mismatch between IT and EN: {mismatched}")

    def test_suggestions_have_no_mojibake_and_shot_types_exclude_aspect_formats(self):
        mojibake_files = []
        for path in sorted((ROOT / "suggestions").rglob("*.txt")):
            text = path.read_text(encoding="utf-8-sig")
            if "â€" in text or "Ã" in text:
                mojibake_files.append(str(path.relative_to(ROOT)))
        self.assertEqual(mojibake_files, [])

        example_settings = json.loads((ROOT / "config/settings.example.json").read_text(encoding="utf-8"))
        self.assertFalse(any("[Format]" in s for s in example_settings["SHOT_TYPES"]))

        ref_ctx = (ROOT / "suggestions/system/Video_First_Last_Reference_Context.txt").read_text(encoding="utf-8")
        self.assertIn("{prompt_img}", ref_ctx)
        self.assertIn("{desc_last_frame}", ref_ctx)
        self.assertIn("does not enforce a native first/last frame lock", ref_ctx)


if __name__ == "__main__":
    unittest.main()
