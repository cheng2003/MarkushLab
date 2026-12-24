"""MarkushLab. Legacy module names resolve only after canonical packages."""
from pathlib import Path

# Keep pre-refactor Python clients working without importing all services at startup.
__path__.append(str(Path(__file__).with_name("_compat")))
