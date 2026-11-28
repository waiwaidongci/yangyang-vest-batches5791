import argparse
import logging
import threading
import time

from redis import RedisError

from migrations.bootstrap import bootstrap
from src.config.settings import ARTIFACT_DIR
from src.services.execution import claim, execute, recover_jobs
from src.services.queue import QUEUE_KEY, redis_client

HEARTBEAT = ARTIFACT_DIR / 'worker.heartbeat'


def pulse(stop):
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    while not stop.is_set():
        HEARTBEAT.touch()
        stop.wait(2)


def healthy():
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < 15
    except FileNotFoundError:
        return False


def worker():
    logging.basicConfig(level=logging.INFO)
    bootstrap()
    recover_jobs()
    stop = threading.Event()
    thread = threading.Thread(target=pulse, args=(stop,), daemon=True)
    thread.start()
    try:
        while True:
            job = claim()
            if job is not None:
                execute(job)
                continue
            try:
                redis_client.brpop(QUEUE_KEY, timeout=2)
            except RedisError:
                time.sleep(1)
    finally:
        stop.set()
        thread.join()
        HEARTBEAT.unlink(missing_ok=True)


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--check', action='store_true', help='check the running worker heartbeat')
    if cli.parse_args().check:
        raise SystemExit(0 if healthy() else 1)
    worker()
