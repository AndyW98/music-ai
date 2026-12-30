"""Small JSON files under work/web that the page keeps between starts."""

import json
import os
import threading


class Store:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.data = data if isinstance(data, dict) else {}

    def update(self, **changes):
        with self.lock:
            self.data = self.data | changes
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Replace in one step, so that a crash cannot leave half a file.
            spare = self.path.with_suffix(".tmp")
            spare.unlink(missing_ok=True)
            spare.touch(0o600)  # settings can hold an API key
            spare.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(spare, self.path)
        return self.data
