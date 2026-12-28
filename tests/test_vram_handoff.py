"""Memory handoff between the local VLM and ComfyUI, against a small fake ComfyUI server."""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from core import config, hardware

GB = 1024 ** 3


class FakeComfyUI:
    def __init__(self, loaded=12, unload_after=1.0, status=200, queue=0):
        self.loaded, self.unload_after, self.status, self.queue = loaded * GB, unload_after, status, queue
        self.free_at, self.free_calls = None, 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                fake.free_calls += 1
                if fake.status == 200:
                    fake.free_at = time.monotonic() + fake.unload_after
                self.reply(fake.status, {})

            def do_GET(self):
                if self.path == "/prompt":
                    return self.reply(200, {"exec_info": {"queue_remaining": fake.queue}})
                used = fake.used()
                self.reply(200, {"devices": [{"torch_vram_total": used, "torch_vram_free": 0,
                                              "vram_free": 24 * GB - used}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def used(self):
        return 0 if self.free_at and time.monotonic() >= self.free_at else self.loaded

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class VramHandoffTest(unittest.TestCase):
    def start(self, last=None, **options):
        fake = FakeComfyUI(**options)
        self.addCleanup(fake.close)
        for target, name, value in ((config, "COMFYUI_URL", fake.url), (config, "KEEP_MODELS_WARM", False),
                                    (hardware, "_ultimo_servizio_usato", last)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def test_waits_until_comfyui_has_really_unloaded(self):
        fake = self.start(last="COMFY_IMG")
        hardware.prepara_vram("VLM")
        self.assertEqual(fake.used(), 0)
        self.assertEqual(hardware._ultimo_servizio_usato, "VLM")

    def test_first_analysis_after_restart_frees_comfyui(self):
        fake = self.start(last=None)
        hardware.prepara_vram("VLM")
        self.assertEqual((fake.free_calls, fake.used()), (1, 0))
        hardware.prepara_vram("VLM")
        self.assertEqual(fake.free_calls, 1)

    def test_refused_release_is_retried(self):
        fake = self.start(last="COMFY_VID", status=500)
        hardware.prepara_vram("VLM")
        self.assertIsNone(hardware._ultimo_servizio_usato)
        fake.status = 200
        hardware.prepara_vram("VLM")
        self.assertEqual(hardware._ultimo_servizio_usato, "VLM")
        self.assertEqual(fake.free_calls, 2)

    def test_busy_comfyui_is_not_reported_as_released(self):
        self.start(queue=1)
        self.assertFalse(hardware._attendi_memoria_comfyui(attesa_max=1.5))

    def test_memory_that_cannot_be_released_does_not_block_forever(self):
        self.start(loaded=2, unload_after=999)
        started = time.monotonic()
        self.assertTrue(hardware._attendi_memoria_comfyui())
        self.assertLess(time.monotonic() - started, 10)

    def test_comfyui_offline_is_not_a_failure(self):
        self.start()
        with patch.object(config, "COMFYUI_URL", "http://127.0.0.1:9"):
            hardware.prepara_vram("VLM")
        self.assertEqual(hardware._ultimo_servizio_usato, "VLM")

    def test_failed_vlm_unload_is_retried_before_comfyui_work(self):
        self.start(last="VLM")
        with patch.object(hardware, "libera_modelli_vlm", side_effect=["⚠️ busy", "✅ done"]) as unload:
            hardware.prepara_vram("COMFY_IMG")
            self.assertIsNone(hardware._ultimo_servizio_usato)
            hardware.prepara_vram("COMFY_IMG")
        self.assertEqual(unload.call_count, 2)
        self.assertEqual(hardware._ultimo_servizio_usato, "COMFY_IMG")


if __name__ == "__main__":
    unittest.main()
