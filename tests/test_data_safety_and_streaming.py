"""Data is never lost by accident, and progress sends only what changed."""
import re
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core import config, sessione, workflow_registry
from utils.ui_stream import only_changes

CLASSIC = {"generation_mode": "Classica (1 Immagine)", "lingua_selezionata": "IT"}


class TempOutputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.session = dict(CLASSIC)
        for target in (
            patch.object(config, "STUDIO_OUTPUT_DIR", str(self.tmp)),
            patch.object(sessione, "carica_ultima_sessione", lambda: dict(self.session)),
            patch.object(sessione, "salva_sessione", self.session.update),
        ):
            target.start()
            self.addCleanup(target.stop)

    def images(self, count):
        from PIL import Image
        paths = []
        for number in range(count):
            path = self.tmp / f"image_{number:03d}.png"
            Image.new("RGB", (2, 2)).save(path)
            paths.append(str(path))
        return paths


class GalleryTest(TempOutputTest):
    def thumbnails(self, html):
        return {int(idx): name for name, idx in re.findall(
            r'([^/"]+\.png)\?v=\d+" class="gallery-thumbnail" data-idx="(\d+)"', html)}

    def test_clearing_the_view_keeps_the_subjects_archive(self):
        from events.rendering_gallery_sync import svuota_vista_galleria
        subject = self.tmp / "subjects" / "abc.txt"
        subject.parent.mkdir()
        subject.write_text("a detective")
        svuota_vista_galleria({"immagini_generate_cumulate": ["x.png"]})
        self.assertEqual(subject.read_text(), "a detective")

    def test_click_selects_the_image_shown_after_a_deletion_in_a_large_gallery(self):
        from events.rendering_gallery_sync import gestisci_trigger_galleria_html
        from utils.gallery_commands import gallery_item_key
        paths = self.images(105)
        state = {"immagini_generate_cumulate": list(paths)}
        row = gestisci_trigger_galleria_html(f"DELETE_KEY_{gallery_item_key(paths[50])}_1_1", state)
        shown = self.thumbnails(row[3]["value"])
        self.assertEqual(len(shown), 104)
        for idx in (0, 50, 103):
            gestisci_trigger_galleria_html(f"SELECT_{idx}_1", state)
            self.assertEqual(Path(state["percorso_immagine_selezionata"]).name, shown[idx])

    def test_missing_and_repeated_entries_do_not_shift_positions(self):
        from utils.html_utils import compila_galleria_html
        a, b = self.images(2)
        paths = [a, a, None, str(self.tmp / "gone.png"), b]
        self.assertEqual(self.thumbnails(compila_galleria_html(paths)),
                         {0: "image_000.png", 4: "image_001.png"})


class WorkflowParamsTest(TempOutputTest):
    def test_unreadable_customizations_are_kept_and_reported_once(self):
        path = self.tmp / "workflow_params.json"
        broken = '{"zimage": {"auraflow_shift": 9,}}'
        path.write_text(broken, encoding="utf-8")
        with patch.object(workflow_registry, "PATH_WORKFLOW_PARAMS", str(path)), \
                patch.object(workflow_registry, "_ultimo_errore_parametri", None), \
                patch.object(workflow_registry.log, "registra") as registra:
            for _ in range(3):
                self.assertEqual(workflow_registry.ottieni_parametri_avanzati_workflow(),
                                 workflow_registry.DEFAULT_WORKFLOW_PARAMS)
            self.assertEqual(path.read_text(encoding="utf-8"), broken)
            self.assertEqual(registra.call_count, 1)
            path.write_text('{"zimage": {"auraflow_shift": 9}}', encoding="utf-8")
            self.assertEqual(workflow_registry.ottieni_parametri_avanzati_workflow(),
                             {"zimage": {"auraflow_shift": 9}})


class StreamingTest(TempOutputTest):
    def test_unchanged_text_is_sent_once_and_changes_always_arrive(self):
        closed = []

        @only_changes(1, 2)
        def handler():
            try:
                yield "10%", "gallery", "log 1", {}
                yield "20%", "gallery", "log 1", {}
                yield "20%", "gallery", "log 2", {}
                yield "done", "gallery + 1", "log 2", {}
            finally:
                closed.append(True)

        rows = list(handler())
        self.assertEqual([row[0] for row in rows], ["10%", "20%", "20%", "done"])
        self.assertEqual([row[1] if isinstance(row[1], str) else "-" for row in rows],
                         ["gallery", "-", "-", "gallery + 1"])
        self.assertEqual([row[2] if isinstance(row[2], str) else "-" for row in rows],
                         ["log 1", "-", "log 2", "-"])
        self.assertEqual(closed, [True])
        self.assertIsInstance(next(handler())[1], str)

        stream = handler()
        next(stream)
        stream.close()
        self.assertEqual(len(closed), 3)

    def test_gallery_is_not_rebuilt_at_every_progress_step(self):
        from generators import image_standard
        from services import comfyui_manager

        def render(*args, **kwargs):
            for step in range(50):
                yield f"{step}%", False, None, 1
            yield "done", True, "new.png", 1

        with patch.object(image_standard, "esegui_rendering_comfyui_core", render), \
                patch.object(image_standard, "compila_galleria_html", side_effect=lambda paths: str(len(paths))) as build:
            comfyui_manager.start_generation()
            self.addCleanup(comfyui_manager.end_generation)
            rows = list(image_standard.genera_immagine_standard(
                "p", "-", 1, "-", 1, "-", 1, 1, 1, 1, 1, "e", "s", 1, 1, 1, {}, "m", "fixed", "1", [], [], "", "", {}))
        self.assertEqual(build.call_count, 2)
        self.assertEqual((rows[0][1], rows[-1][1]), ("0", "1"))


class TimeoutTest(TempOutputTest):
    def cancel(self, running, pending):
        from services import comfyui_manager
        posts = []
        queue = {"queue_running": [[0, i, {}] for i in running], "queue_pending": [[1, i, {}] for i in pending]}
        with patch.object(comfyui_manager.requests, "get", return_value=types.SimpleNamespace(json=lambda: queue)), \
                patch.object(comfyui_manager.requests, "post", side_effect=lambda url, json, timeout: (
                    posts.append((url.rsplit("/", 1)[1], json)), types.SimpleNamespace(raise_for_status=lambda: None))[1]):
            return comfyui_manager.annulla_lavoro_scaduto("mine"), posts

    def test_only_the_timed_out_job_is_cancelled(self):
        self.assertEqual(self.cancel(["mine"], ["other"]), (True, [("interrupt", {"prompt_id": "mine"})]))
        self.assertEqual(self.cancel(["other"], ["mine"]), (True, [("queue", {"delete": ["mine"]})]))
        self.assertEqual(self.cancel(["other"], []), (False, []))

    def monitor(self, cancelled, recovered=None):
        from generators import image_utils
        from services import comfyui_manager
        comfyui_manager.start_generation()
        self.addCleanup(comfyui_manager.end_generation)
        with patch.object(image_utils, "stream_webhook_events", lambda *a, **k: iter([("timeout", None)])), \
                patch.object(comfyui_manager, "annulla_lavoro_scaduto", return_value=cancelled) as cancel, \
                patch.object(image_utils, "recupera_file_generato", return_value=recovered) as recover:
            rows = list(image_utils.monitora_e_salva_singolo_task("mine", {}, "p", "Z-Image Turbo", 1, 0, 1, "", {}))
        cancel.assert_called_once_with("mine")
        return rows, recover

    def test_timeout_cancels_and_reports_an_error(self):
        rows, recover = self.monitor(cancelled=True)
        self.assertTrue(rows[-1][0].startswith("❌"))
        recover.assert_not_called()

    def test_image_finished_at_the_last_moment_is_recovered(self):
        raw = self.tmp / "raw.png"
        raw.write_text("png")
        rows, _ = self.monitor(cancelled=False, recovered=str(raw))
        self.assertTrue(rows[-1][1])
        self.assertTrue(Path(rows[-1][2]).exists())


if __name__ == "__main__":
    unittest.main()
