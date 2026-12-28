"""Thread-safe execution state controller for generation, batch, stop, skip, and progress."""

from contextlib import contextmanager
import threading
from typing import Dict, Optional


class ExecutionState:
    """Synchronized runtime state shared across UI, VLM, ComfyUI, and batch workers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._generazione_attiva: bool = False
        self._batch_attivo: bool = False
        self._vlm_interrotto: bool = False
        self._skip_richiesto: bool = False
        self._progress_percent: int = 0
        self._progress_active: bool = False
        self._run_id: int = 0

    @property
    def generazione_attiva(self) -> bool:
        with self._lock:
            return self._generazione_attiva

    @generazione_attiva.setter
    def generazione_attiva(self, value: bool) -> None:
        with self._lock:
            self._generazione_attiva = bool(value)

    @property
    def batch_attivo(self) -> bool:
        with self._lock:
            return self._batch_attivo

    @batch_attivo.setter
    def batch_attivo(self, value: bool) -> None:
        with self._lock:
            self._batch_attivo = bool(value)

    @property
    def vlm_interrotto(self) -> bool:
        with self._lock:
            return self._vlm_interrotto

    @vlm_interrotto.setter
    def vlm_interrotto(self, value: bool) -> None:
        with self._lock:
            self._vlm_interrotto = bool(value)

    @property
    def skip_richiesto(self) -> bool:
        with self._lock:
            return self._skip_richiesto

    @skip_richiesto.setter
    def skip_richiesto(self, value: bool) -> None:
        with self._lock:
            self._skip_richiesto = bool(value)

    def start_generation(self, reset_interrupt: bool = True) -> int:
        with self._lock:
            if reset_interrupt:
                self._vlm_interrotto = False
            self._generazione_attiva = True
            self._run_id += 1
            return self._run_id

    def end_generation(self) -> None:
        with self._lock:
            self._generazione_attiva = False

    def start_batch(self) -> int:
        with self._lock:
            self._vlm_interrotto = False
            self._generazione_attiva = True
            self._batch_attivo = True
            self._run_id += 1
            return self._run_id

    def end_batch(self) -> None:
        with self._lock:
            self._batch_attivo = False
            self._generazione_attiva = False

    def request_stop(self) -> None:
        with self._lock:
            self._generazione_attiva = False
            self._batch_attivo = False
            self._vlm_interrotto = True
            self._skip_richiesto = False

    def request_vlm_interrupt(self) -> None:
        with self._lock:
            self._vlm_interrotto = True

    def clear_interrupt(self) -> None:
        with self._lock:
            self._vlm_interrotto = False

    def request_skip(self) -> None:
        with self._lock:
            self._skip_richiesto = True

    def clear_skip(self) -> None:
        with self._lock:
            self._skip_richiesto = False

    def consume_skip(self) -> bool:
        """Atomically check and clear the single-generation skip request."""
        with self._lock:
            if self._skip_richiesto:
                self._skip_richiesto = False
                return True
            return False

    def is_busy(self) -> bool:
        with self._lock:
            return self._generazione_attiva or self._batch_attivo

    def is_generation_active(self) -> bool:
        with self._lock:
            return self._generazione_attiva

    def is_batch_active(self) -> bool:
        with self._lock:
            return self._batch_attivo

    def is_interrupted(self) -> bool:
        with self._lock:
            return self._vlm_interrotto

    def set_progress(self, percent: int) -> None:
        with self._lock:
            self._progress_percent = max(0, min(100, int(percent)))
            self._progress_active = True

    def clear_progress(self) -> None:
        with self._lock:
            self._progress_active = False

    def reset_progress(self) -> None:
        with self._lock:
            self._progress_percent = 0
            self._progress_active = False

    def get_progress(self) -> Optional[int]:
        with self._lock:
            if self._progress_active:
                return self._progress_percent
            return None

    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            return {
                "generazione_attiva": self._generazione_attiva,
                "batch_attivo": self._batch_attivo,
                "vlm_interrotto": self._vlm_interrotto,
                "skip_richiesto": self._skip_richiesto,
                "progress_percent": self._progress_percent,
                "progress_active": self._progress_active,
                "run_id": self._run_id,
            }

    @contextmanager
    def generation_scope(self, reset_interrupt: bool = True):
        run_id = self.start_generation(reset_interrupt=reset_interrupt)
        try:
            yield run_id
        finally:
            self.end_generation()

    @contextmanager
    def batch_scope(self):
        run_id = self.start_batch()
        try:
            yield run_id
        finally:
            self.end_batch()


execution_state = ExecutionState()
