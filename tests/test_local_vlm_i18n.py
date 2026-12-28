import importlib.util
import json
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core.execution_state import ExecutionState

ROOT = Path(__file__).resolve().parents[1]


class FakeStreamer:
    def __init__(self, tokenizer, **kwargs):
        self.items = []
        self.closed = False

    def put(self, value):
        self.items.append(value)

    def end(self):
        self.closed = True

    def __next__(self):
        if self.items:
            return self.items.pop(0)
        raise StopIteration


class LocalVlmAndI18nTests(unittest.TestCase):
    def _load_local_vlm(self, lang_dict, generate_fn):
        state = ExecutionState()
        fake_manager = types.SimpleNamespace(
            start_generation=state.start_generation,
            end_generation=state.end_generation,
            generazione_attiva=False,
            vlm_interrotto=False,
        )

        # Keep SimpleNamespace flags in sync with ExecutionState for the test.
        class ManagerProxy:
            @property
            def generazione_attiva(self):
                return state.generazione_attiva

            @property
            def vlm_interrotto(self):
                return state.vlm_interrotto

            def start_generation(self, reset_interrupt=True):
                return state.start_generation(reset_interrupt=reset_interrupt)

            def end_generation(self):
                state.end_generation()

        manager = ManagerProxy()
        captured_kwargs = {}

        class FakeModel:
            def parameters(self):
                return iter([types.SimpleNamespace(device="cpu")])

            def generate(self, **kwargs):
                captured_kwargs.update(kwargs)
                generate_fn(kwargs["streamer"], kwargs)

        fake_loader = types.ModuleType("services.vlm_loader")
        fake_loader._modello_corrente = FakeModel()
        fake_loader._nome_modello_caricato = "test-model"
        fake_loader._carica_modello_se_necessario = lambda *a, **k: (FakeModel(), object())
        fake_loader._normalizza_nome_modello = lambda name: name or "test-model"
        fake_loader._ottieni_tokenizer = lambda proc: object()
        fake_loader._ottieni_testi_vlm = lambda: dict(lang_dict)
        fake_loader._e_processore_multimodale = lambda proc: False
        fake_loader._prepara_input_sicuro = lambda proc, text, img, dev: {"input_ids": [1, 2]}
        fake_loader.libera_memoria_vlm = lambda: None
        fake_loader.ottieni_modelli_disponibili = lambda: ["test-model"]
        fake_loader.warm_up_vlm = lambda *a: None
        fake_loader.InterruptCriteria = lambda: (lambda *a, **k: False)

        fake_progress = types.ModuleType("services.model_load_progress")

        def fake_load_with_progress(fn, *args, **kwargs):
            if False:
                yield None
            return fn(*args, **kwargs)

        fake_progress.load_with_progress = fake_load_with_progress

        fake_services = types.ModuleType("services")
        fake_services.comfyui_manager = manager
        fake_services.vlm_loader = fake_loader

        fake_transformers = types.ModuleType("transformers")
        fake_transformers.TextIteratorStreamer = FakeStreamer
        fake_transformers.StoppingCriteriaList = lambda items: list(items)

        fake_chat = types.ModuleType("utils.model_chat")
        fake_chat.format_model_chat = lambda proc, messages, name: "formatted"

        patcher = patch.dict(
            "sys.modules",
            {
                "services": fake_services,
                "services.comfyui_manager": manager,
                "services.vlm_loader": fake_loader,
                "services.model_load_progress": fake_progress,
                "transformers": fake_transformers,
                "utils.model_chat": fake_chat,
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        spec = importlib.util.spec_from_file_location("tested_local_vlm", ROOT / "services/local_vlm.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, state, captured_kwargs

    def test_language_files_have_vlm_error_and_validation_keys(self):
        required = {
            "vlm_error_analysis": True,
            "vlm_error_refinement": True,
            "vlm_error_timeline": True,
            "vlm_refine_empty": False,
        }
        for filename in ("languages/it.json", "languages/en.json"):
            data = json.loads((ROOT / filename).read_text(encoding="utf-8"))
            vlm = data["notifiche_e_stati"]["vlm"]
            for key, expects_error in required.items():
                self.assertIn(key, vlm, f"{key} missing in {filename}")
                if expects_error:
                    self.assertIn("{error}", vlm[key])
                    self.assertTrue(vlm[key].startswith("❌"))
                else:
                    self.assertTrue(vlm[key].startswith("⚠️"))

    def test_shared_inference_streams_and_cleans_up_state(self):
        lang = {
            "vlm_ready_regia": "ready",
            "vlm_regia": "running",
            "vlm_error_timeline": "❌ Timeline error: {error}",
        }

        def generate(streamer, kwargs):
            streamer.put("Shot 1. ")
            streamer.put("Shot 2.")

        mod, state, captured = self._load_local_vlm(lang, generate)
        out = list(mod.genera_prompt_video_timeline("compile this", "test-model", preserve_content=True))

        self.assertEqual(out[-1], "Shot 1. Shot 2.")
        self.assertFalse(state.generazione_attiva)
        self.assertFalse(captured["do_sample"])
        self.assertEqual(captured["repetition_penalty"], 1.0)
        self.assertNotIn("temperature", captured)

    def test_shared_inference_reports_localized_error_and_resets_state(self):
        lang = {
            "vlm_ready_analisi": "ready",
            "vlm_elaborazione": "running",
            "vlm_error_analysis": "❌ Local analysis error: {error}",
        }

        def generate(streamer, kwargs):
            raise RuntimeError("CUDA OOM")

        mod, state, _ = self._load_local_vlm(lang, generate)
        out = list(mod.genera_prompt_immagine(None, "", "hello", "test-model"))

        self.assertEqual(out[-1], "❌ Local analysis error: CUDA OOM")
        self.assertFalse(state.generazione_attiva)

    def test_refine_empty_description_uses_localized_message(self):
        lang = {"vlm_refine_empty": "⚠️ No previous description to refine. Run analysis first."}
        mod, state, _ = self._load_local_vlm(lang, lambda s, k: None)
        out = list(mod.affina_descrizione_immagine("   ", "make it brighter", "", "test-model"))
        self.assertEqual(out, ["⚠️ No previous description to refine. Run analysis first."])
        self.assertFalse(state.generazione_attiva)


if __name__ == "__main__":
    unittest.main()
