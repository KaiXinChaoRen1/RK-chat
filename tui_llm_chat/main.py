from __future__ import annotations

import logging
from pathlib import Path

from .app import ChatApp
from .config import ConfigError, load_config
from .db import DB


def setup_logging() -> None:
    data_dir = Path("data")
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "app.log"
    log_path.touch(exist_ok=True)
    logging.basicConfig(
        filename=log_path,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main() -> None:
    setup_logging()
    try:
        config = load_config()
    except ConfigError as exc:
        print(exc)
        print("Example: cp config.example.yaml config.yaml")
        return

    db = DB()
    try:
        db.init()
    except Exception:
        logging.exception("Database initialization failed.")
        print("Database initialization failed. See data/app.log for details.")
        db.close()
        return

    try:
        ChatApp(config, db).run()
    finally:
        db.close()


if __name__ == "__main__":
    main()
