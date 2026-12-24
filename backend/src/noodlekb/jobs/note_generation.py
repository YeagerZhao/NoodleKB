"""One local consumer, sequential Atoms; no extra provider retries or task system."""
import logging
import threading

from ..errors import KnowledgeError


class NoteGenerationWorker:
    def __init__(self, generation, *, on_published=None):
        self.generation = generation
        self.on_published = on_published
        self._shutdown = threading.Event()
        self.generation.stop_requested = self._shutdown.is_set
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._shutdown.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="noodlekb-notes")
        self._thread.start()

    def stop(self, timeout=60):
        self._shutdown.set()
        if self._thread is not None:
            self._thread.join(timeout)
        return self._thread is None or not self._thread.is_alive()

    def run_once(self):
        if self._shutdown.is_set():
            return False
        job_id = self.generation.jobs.next_job()
        if job_id is None:
            return False
        try:
            job = self.generation.run(job_id)
        except KnowledgeError as error:
            if error.code == "GENERATION_BUSY":
                # The active consumer owns the task; yield using the normal wait.
                return False
            if error.code == "SERVICE_NOT_READY":
                raise
            # Recovery and validation can reject a job before run() enters its
            # execution try block. That job must not kill the shared consumer.
            self.generation.jobs.change(job_id, state="FAILED", error_code=error.code)
            logging.getLogger(__name__).warning("Note job failed (%s)", error.code)
        except Exception:
            self.generation.jobs.change(job_id, state="FAILED", error_code="GENERATION_EXECUTION_UNKNOWN")
            logging.getLogger(__name__).warning("Note job failed (GENERATION_EXECUTION_UNKNOWN)")
        else:
            if self.on_published and job and job["state"] == "COMPLETED" and not self._shutdown.is_set():
                try:
                    self.on_published(job)
                except Exception:
                    # Failure to propose an edit must never undo publication.
                    logging.getLogger(__name__).warning("Note saved; follow-up needs confirmation in chat.")
        return True

    def _loop(self):
        while not self._shutdown.is_set():
            try:
                if self.run_once():
                    continue
            except KnowledgeError as error:
                logging.getLogger(__name__).warning("Note worker stopped (%s)", error.code)
                return
            except Exception:
                # No task could be safely loaded or its failure persisted. Do
                # not spin indefinitely against a broken store/consumer.
                logging.getLogger(__name__).warning("Note worker stopped after an unrecorded service error")
                return
            self._shutdown.wait(0.5)
