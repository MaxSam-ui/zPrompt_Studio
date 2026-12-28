import threading
import unittest

from core.execution_state import ExecutionState, execution_state


class ExecutionStateTests(unittest.TestCase):
    def test_initial_state_and_generation_lifecycle(self):
        state = ExecutionState()
        self.assertFalse(state.is_busy())
        self.assertFalse(state.is_generation_active())
        self.assertFalse(state.is_batch_active())
        self.assertFalse(state.is_interrupted())
        self.assertIsNone(state.get_progress())

        state.request_vlm_interrupt()
        self.assertTrue(state.is_interrupted())

        run_id = state.start_generation()
        self.assertEqual(run_id, 1)
        self.assertTrue(state.is_generation_active())
        self.assertTrue(state.is_busy())
        self.assertFalse(state.is_interrupted())

        state.end_generation()
        self.assertFalse(state.is_generation_active())
        self.assertFalse(state.is_busy())

    def test_batch_lifecycle_and_stop(self):
        state = ExecutionState()
        run_id = state.start_batch()
        self.assertEqual(run_id, 1)
        self.assertTrue(state.is_generation_active())
        self.assertTrue(state.is_batch_active())
        self.assertTrue(state.is_busy())
        self.assertFalse(state.is_interrupted())

        state.request_skip()
        self.assertTrue(state.skip_richiesto)

        state.request_stop()
        self.assertFalse(state.is_busy())
        self.assertFalse(state.is_generation_active())
        self.assertFalse(state.is_batch_active())
        self.assertTrue(state.is_interrupted())
        self.assertFalse(state.skip_richiesto)

    def test_context_managers_clean_up_on_exception(self):
        state = ExecutionState()
        with self.assertRaises(RuntimeError):
            with state.generation_scope():
                self.assertTrue(state.is_generation_active())
                raise RuntimeError("boom")
        self.assertFalse(state.is_generation_active())

        with self.assertRaises(ValueError):
            with state.batch_scope():
                self.assertTrue(state.is_batch_active())
                self.assertTrue(state.is_generation_active())
                raise ValueError("boom")
        self.assertFalse(state.is_batch_active())
        self.assertFalse(state.is_generation_active())

    def test_progress_tracking_and_clamping(self):
        state = ExecutionState()
        self.assertIsNone(state.get_progress())
        state.set_progress(42)
        self.assertEqual(state.get_progress(), 42)
        state.set_progress(150)
        self.assertEqual(state.get_progress(), 100)
        state.set_progress(-10)
        self.assertEqual(state.get_progress(), 0)
        state.clear_progress()
        self.assertIsNone(state.get_progress())
        state.set_progress(55)
        state.reset_progress()
        self.assertIsNone(state.get_progress())
        self.assertEqual(state.snapshot()["progress_percent"], 0)

    def test_consume_skip_is_atomic_under_contention(self):
        state = ExecutionState()
        for _ in range(50):
            state.request_skip()
            barrier = threading.Barrier(8)
            results = []
            results_lock = threading.Lock()

            def worker():
                barrier.wait()
                won = state.consume_skip()
                with results_lock:
                    results.append(won)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(results.count(True), 1)
            self.assertFalse(state.skip_richiesto)

    def test_concurrent_transitions_preserve_invariants(self):
        state = ExecutionState()
        errors = []

        def batch_worker():
            try:
                for _ in range(200):
                    state.start_batch()
                    snap = state.snapshot()
                    if snap["batch_attivo"] and not snap["generazione_attiva"]:
                        errors.append(f"Invalid snapshot: {snap}")
                    state.end_batch()
            except Exception as exc:
                errors.append(str(exc))

        def stop_worker():
            try:
                for i in range(200):
                    state.set_progress(i % 101)
                    if i % 5 == 0:
                        state.request_stop()
                    else:
                        state.start_generation()
                        state.end_generation()
            except Exception as exc:
                errors.append(str(exc))

        threads = [
            threading.Thread(target=batch_worker),
            threading.Thread(target=batch_worker),
            threading.Thread(target=stop_worker),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])

    def test_comfyui_manager_module_proxy_syncs_with_execution_state(self):
        from services import comfyui_manager

        self.addCleanup(execution_state.request_stop)
        self.addCleanup(execution_state.clear_interrupt)
        self.addCleanup(execution_state.reset_progress)

        comfyui_manager.start_batch()
        self.assertTrue(comfyui_manager.generazione_attiva)
        self.assertTrue(comfyui_manager.batch_attivo)
        self.assertTrue(execution_state.is_busy())
        self.assertTrue(comfyui_manager.is_busy())

        comfyui_manager.generazione_attiva = False
        self.assertFalse(execution_state.generazione_attiva)

        comfyui_manager.vlm_interrotto = True
        self.assertTrue(execution_state.is_interrupted())

        comfyui_manager.skip_richiesto = True
        self.assertTrue(comfyui_manager.consume_skip())
        self.assertFalse(comfyui_manager.skip_richiesto)

        execution_state.set_progress(73)
        self.assertEqual(comfyui_manager.get_progresso(), 73)
        comfyui_manager.reset_progresso()
        self.assertIsNone(comfyui_manager.get_progresso())

        comfyui_manager.end_batch()
        self.assertFalse(comfyui_manager.is_busy())


if __name__ == "__main__":
    unittest.main()
