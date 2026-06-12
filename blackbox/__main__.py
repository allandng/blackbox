from __future__ import annotations

import argparse
import asyncio
import logging


def main() -> None:
    parser = argparse.ArgumentParser(prog="blackbox")
    parser.add_argument("command",
                        choices=["daemon", "api", "digest", "install-agent"],
                        help="daemon: run ingestion; api: run query server; "
                             "digest: write today's anomaly digest now; "
                             "install-agent: write launchd plist (no auto-enable)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    if args.command == "daemon":
        from .config import Config
        from .daemon import Daemon
        asyncio.run(Daemon(Config()).run())
    elif args.command == "digest":
        from .config import Config
        from .digest import write_digest
        from .llm import LLM
        from .store import VectorStore
        cfg = Config()
        store = VectorStore(cfg.db_path, dim=cfg.embed_dim)
        path = write_digest(store, LLM(cfg.llm_base_url, cfg.llm_model),
                            cfg.data_dir)
        print(path)
        print(path.read_text())
    elif args.command == "install-agent":
        from .agent import install_agent
        install_agent()
    else:
        from .api.server import main as api_main
        api_main()


if __name__ == "__main__":
    main()
