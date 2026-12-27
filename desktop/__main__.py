"""How the installed app starts: its Python is given this folder, and so finds nothing but the app's own files in it."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("main.py")), run_name="__main__")
