import logging

import uvicorn

from hub.core.config import get_settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = get_settings()
    if s.host not in ("127.0.0.1", "localhost", "::1"):
        logging.getLogger("hub").warning(
            "Binding to %s exposes Local AI Hub beyond this machine. There is no authentication.", s.host)
    uvicorn.run("hub.main:app", host=s.host, port=s.port, log_level="info")


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["doctor"]:
        from hub.doctor import main as doctor_main

        sys.exit(doctor_main(sys.argv[2:]))
    main()
