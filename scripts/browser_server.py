import os
import tempfile
from pathlib import Path

import uvicorn

from markush.app import create_app


def serve(data):
    app = create_app(data, static_dir=os.environ.get("MARKUSH_BROWSER_STATIC"))
    app.state.store.initialize()
    password = os.environ["MARKUSH_BROWSER_PASSWORD"]
    app.state.store.add_user("browser-test", password)
    app.state.store.add_user("browser-admin", password, admin=True)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MARKUSH_BROWSER_PORT", 18765)), access_log=False)


def main():
    if directory := os.environ.get("MARKUSH_BROWSER_DATA"):
        data = Path(directory).resolve()
        data.mkdir(parents=True)
        serve(data)
    else:
        with tempfile.TemporaryDirectory(prefix="markush-browser-") as data:
            serve(data)


if __name__ == "__main__":
    main()

