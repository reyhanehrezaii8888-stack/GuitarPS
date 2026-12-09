"""Run one Bale polling worker against a separate test database (Linux)."""
import fcntl
import logging
import os
import time
from contextlib import closing, contextmanager
from pathlib import Path

from bale_billing import BaleClient, BaleUnavailable, BaleWorker, test_checkout_enabled
from main import DB_FILE, get_db_connection, init_db

TEST_PROVIDER = 'WALLET-TEST-1111111111111111'  # Public test value from docs.bale.ai.
logger = logging.getLogger('guitarps.bale')


@contextmanager
def transaction():
    with closing(get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        yield conn


def main():
    db_path = Path(DB_FILE).resolve()
    if not test_checkout_enabled(DB_FILE):
        raise SystemExit('Use BALE_TEST_MODE=1, BALE_PAYMENTS_ENABLED=1 and a separate test DB outside /data.')
    token = os.getenv('BALE_BOT_TOKEN', '')
    try:
        api = BaleClient(token)
    except ValueError:
        raise SystemExit('Configure BALE_BOT_TOKEN in the worker environment.') from None
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with db_path.with_suffix(db_path.suffix + '.bale.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('A Bale worker is already using this database.') from None
        init_db()
        worker = BaleWorker(transaction, api, TEST_PROVIDER)
        while True:
            try:
                worker.poll_once()
                time.sleep(0.25)
            except BaleUnavailable:
                logger.warning('Bale polling is unavailable; retrying.')
                time.sleep(2)


if __name__ == '__main__':
    main()
