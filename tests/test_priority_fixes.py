"""Regression tests for the seven priority bugs found in the December 2026 review."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import gradio as gr

from core import config, sessione, workflow_registry
from core.execution_state import execution_state
from utils.generation_stream import MODEL_IN_USE

ROOT = Path(__file__).resolve().parents[1]


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(execution_state.end_batch)
        self.addCleanup(execution_state.clear_interrupt)


class EditModelTest(unittest.TestCase):
    def run_edit(self, model, sampler="euler"):
        from events import rendering_logic
        from generators import image
        received = {}

        def fake(*args, **kwargs):
            received.update(sampler=args[16], model=args[22])
            yield "done"

        with patch.object(image, "genera_immagine_con_monitor", fake), \
                patch.object(sessione, "salva_sessione"), \
                patch.object(workflow_registry, "valida_e_normalizza_lora_modello", lambda name, _: name):
            list(rendering_logic.avvia_generazione_immagine_con_normalizzazione(
                1, "m", "-", "", "", "make it red", "-", 1, "-", 1, "-", 1, "1024", "1024", 1,
                12, sampler, "ideogram4", 5, .3, 1, {}, model, "randomize", "", "Edit", "-", "3", True, .35))
        return received

    def test_selected_edit_model_and_its_sampler_are_used(self):
        # uni_pc exists for Ideogram Edit but not for MiniMax Edit.
        self.assertEqual(self.run_edit("Ideogram 4.6 Edit", "uni_pc"),
                         {"model": "Ideogram 4.6 Edit", "sampler": "uni_pc"})
        self.assertEqual(self.run_edit("MiniMax H3 Image")["model"], "MiniMax H3 Image")

    def test_generation_only_model_falls_back_to_an_edit_model(self):
        self.assertEqual(self.run_edit("Z-Image Turbo")["model"], "MiniMax H3 Image")


class VideoExtensionTest(TempDirTest):
    def extend(self, state, copies, merge_ok):
        from core import hardware
        from generators import video
        from services import comfyui_manager
        merges = []

        def step(*args, **kwargs):
            raw = self.tmp / f"raw_{time.time_ns()}.mp4"
            raw.write_text("clip")
            args[23].append(str(raw))
            yield gr.update(), "...", "", None

        def merge(clips, output, durata_clip=None):
            merges.append([os.path.basename(clip) for clip in clips])
            Path(output).write_text("film")
            return merge_ok

        with patch.object(video, "genera_video_con_monitor_passo_comfy", step), \
                patch.object(video, "fondi_video_mp4_ffmpeg", merge), \
                patch.object(hardware, "prepara_vram"), \
                patch.object(comfyui_manager, "is_comfyui_running", return_value=True), \
                patch.object(sessione, "salva_sessione"), \
                patch.object(sessione, "carica_ultima_sessione", return_value={"lingua_selezionata": "IT"}), \
                patch.object(config, "STUDIO_OUTPUT_DIR", str(self.tmp / "out")):
            rows = list(video.genera_video_con_monitor(
                1, "m", "a red car drives along the coast", "-", 1, "-", 1, "-", 1, "", "24", 4.0,
                "16:9", "480p", 1, .9, 5, "123", "fixed", None, state, "", None, True, copies))
        return rows, merges

    def state(self):
        original = self.tmp / "original.mp4"
        original.write_text("film")
        return {"is_extension": True, "clip_chain": [str(original)]}

    def test_failed_merge_keeps_chain_and_retry_does_not_duplicate(self):
        state = self.state()
        chain = list(state["clip_chain"])
        rows, _ = self.extend(state, 1, merge_ok=False)
        self.assertIn("Segmento generato e salvato", rows[-1][1])
        self.assertEqual(state["clip_chain"], chain)
        self.assertTrue(state["is_extension"])
        self.assertEqual([p.name for p in (self.tmp / "out").rglob("*film_fuso*")], [])

        rows, merges = self.extend(state, 1, merge_ok=True)
        self.assertEqual(len(merges[0]), 2)
        self.assertTrue(rows[-1][1].startswith("✅"))

    def test_every_copy_extends_the_original_film(self):
        rows, merges = self.extend(self.state(), 2, merge_ok=True)
        self.assertEqual([clips[0] for clips in merges], ["original.mp4", "original.mp4"])
        self.assertEqual([len(clips) for clips in merges], [2, 2])
        self.assertIn("film_fuso_c2", os.path.basename(rows[-1][0]))


class UniqueNameTest(TempDirTest):
    def test_brackets_do_not_hide_existing_files(self):
        folder = self.tmp / "out [a]"
        folder.mkdir()
        names = []
        for _ in range(3):
            name = config.genera_nome_univoco(str(folder), "foto [1]", "png")
            (folder / name).write_text("x")
            names.append(name)
        self.assertEqual(names, [f"foto [1]_{n:04d}.png" for n in (1, 2, 3)])


class StopTest(TempDirTest):
    def run_inference(self, during_load=None, generate=None):
        import torch
        from services import local_vlm

        class Model:
            def parameters(self):
                return iter([torch.zeros(1)])

        model = Model()
        model.generate = generate or (lambda **kwargs: None)

        def load(name, progress=None):
            if during_load:
                during_load()
            return model, object()

        class Streamer:
            def __init__(self, *args, **kwargs):
                self.ended = False

            def end(self):
                self.ended = True

            def __next__(self):
                time.sleep(.005)
                if self.ended:
                    raise StopIteration
                from queue import Empty
                raise Empty

        with patch.object(local_vlm, "_carica_modello_se_necessario", load), \
                patch.object(local_vlm, "_prepara_input_sicuro", lambda *a: {}), \
                patch.object(local_vlm, "_ottieni_tokenizer", lambda p: None), \
                patch.object(local_vlm, "format_model_chat", lambda *a: "chat"), \
                patch.object(local_vlm, "TextIteratorStreamer", Streamer):
            return list(local_vlm.genera_prompt_immagine(None, "", "hello", "test-model"))

    def test_stop_while_model_loads_prevents_generation(self):
        started = []
        self.run_inference(execution_state.request_stop, lambda **kwargs: started.append(1))
        self.assertEqual(started, [])
        self.assertTrue(execution_state.vlm_interrotto)
        self.assertFalse(execution_state.generazione_attiva)

    def test_generation_runs_when_nobody_stops_it(self):
        started = []
        self.run_inference(None, lambda **kwargs: started.append(1))
        self.assertEqual(started, [1])

    def test_cleanup_stops_generation_before_freeing_memory(self):
        from core import hardware
        from services import vlm_loader
        events = []
        running = threading.Event()

        def generate(**kwargs):
            running.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if any(check(None, None) for check in kwargs["stopping_criteria"]):
                    break
                time.sleep(.005)
            else:
                events.append("never stopped")
            time.sleep(.05)
            events.append("generation ended")

        def brush():
            running.wait(5)
            hardware.libera_risorse_sistema()

        with patch.object(vlm_loader, "_dealloca_modello", lambda: events.append("memory freed")), \
                patch.object(hardware, "aggiorna_e_campiona_stato_immediato", return_value=""):
            thread = threading.Thread(target=brush)
            thread.start()
            self.run_inference(None, generate)
            thread.join(10)
        self.assertEqual(events, ["generation ended", "memory freed"])

    def test_memory_is_not_freed_if_generation_does_not_end(self):
        from services import vlm_loader
        with patch.object(vlm_loader, "_dealloca_modello") as free, MODEL_IN_USE:
            with self.assertRaises(RuntimeError):
                vlm_loader._libera_memoria_globale(attesa_max=.01)
        free.assert_not_called()
        self.assertFalse(MODEL_IN_USE.locked())


class PromptCleanupTest(unittest.TestCase):
    def test_user_words_are_kept_and_labels_removed(self):
        from generators.image_utils import sanitizza_prompt_vlm as clean
        for prompt in ("Ritratto di una donna anziana", "Disegno a matita di un gatto",
                       "Fotografia in bianco e nero di un faro", "Prompt engineer at a desk"):
            self.assertEqual(clean(prompt), prompt)
        self.assertEqual(clean("Prompt: a red car"), "a red car")
        self.assertEqual(clean("```text\nDescription: a red car\n```"), "a red car")
        self.assertEqual(clean("Here is the prompt: a red car"), "a red car")
        self.assertEqual(clean("This image features a red car"), "a red car")


class BrokenSettingsTest(TempDirTest):
    def start(self, relative):
        shutil.copytree(ROOT / "core", self.tmp / "core", ignore=shutil.ignore_patterns("__pycache__"))
        path = self.tmp / relative
        path.parent.mkdir(exist_ok=True)
        text = '{"COMFYUI_DIR": "D:\\ComfyUI"}'
        path.write_text(text, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", "from core import config; print('DIR=' + config.COMFYUI_DIR)"],
            cwd=self.tmp, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(self.tmp)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DIR=C:", result.stdout)
        self.assertIn("double backslashes", result.stdout + result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_app_starts_with_defaults_and_keeps_the_broken_file(self):
        self.start("data/settings.json")

    def test_broken_file_in_the_old_location_is_not_shadowed(self):
        self.start("settings.json")
        self.assertFalse((self.tmp / "data/settings.json").exists())


if __name__ == "__main__":
    unittest.main()
