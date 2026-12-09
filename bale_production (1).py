"""Supervise one production Bale poller alongside the Liara web process."""
import logging
import threading
import time
from pathlib import Path

from bale_billing import GET_UPDATES_READ_TIMEOUT, BaleClient, BaleUnavailable, BaleWorker, object_or_empty

logger = logging.getLogger('guitarps.bale')


class ProductionBalePoller:
    def __init__(self, db_file, transaction, config):
        self.db_file = Path(db_file).resolve()
        self.transaction = transaction
        self.username, token, self.provider = config
        self.api = BaleClient(token)
        self.stop_event = threading.Event()
        self.last_success = None
        self.thread = threading.Thread(target=self.run, name='bale-poller', daemon=True)

    def ready(self):
        last_success = self.last_success
        return (last_success is not None and not self.stop_event.is_set()
                and self.thread.is_alive() and time.monotonic() - last_success < GET_UPDATES_READ_TIMEOUT + 5)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=2)

    def poll(self):
        bot = object_or_empty(self.api.call('getMe'))
        username = bot.get('username')
        if not isinstance(username, str) or username.casefold() != self.username.casefold():
            raise ValueError('Unexpected Bale bot identity')
        worker = BaleWorker(self.transaction, self.api, self.provider)
        while not self.stop_event.is_set():
            worker.poll_once()
            self.last_success = time.monotonic()
            self.stop_event.wait(0.25)

    def run(self):
        # Hold the lock across network calls and retries; never unlink the lock file.
        try:
            import fcntl
            lock_path = self.db_file.with_suffix(self.db_file.suffix + '.bale.lock')
            with lock_path.open('a') as lock:
                logged = False
                while not self.stop_event.is_set():
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if not logged:
                            logger.warning('Waiting for the existing Bale poller to stop.')
                            logged = True
                        self.stop_event.wait(2)
                logged = False
                while not self.stop_event.is_set():
                    try:
                        self.poll()
                    except ValueError:
                        logger.error('Bale poller configuration or bot identity is invalid.')
                        return
                    except Exception as exc:
                        # No raw exception/URL or configuration values in production logs.
                        if not logged or self.last_success is not None:
                            if isinstance(exc, BaleUnavailable):
                                logger.warning('Bale API %s failed: reason=%s http=%s api_code=%s; retrying.',
                                               exc.method, exc.reason, exc.http_status, exc.api_code)
                            else:
                                logger.warning('Bale poller interrupted (%s); retrying.', type(exc).__name__)
                            logged = True
                        self.last_success = None
                        self.stop_event.wait(3 if isinstance(exc, BaleUnavailable) else 5)
        except (ImportError, OSError):
            logger.error('Unable to acquire a local Bale poller lock.')
        finally:
            self.last_success = None
