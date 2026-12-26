"""Single-project entry point. Serve server:app on 127.0.0.1:7948."""

from pathlib import Path
from harness.runtime import Runtime
from workbench.routes import create_app

runtime = Runtime(Path(__file__).resolve().parent)
app = create_app(runtime)
