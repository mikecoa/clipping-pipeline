import os
import sys
import warnings
from pathlib import Path

# pyannote warns at import that torchcodec can't load FFmpeg; the pipeline never
# decodes audio through torchcodec (see compat.py), and the long traceback buried
# real errors in run logs.
warnings.filterwarnings("ignore", message=r"\s*torchcodec is not installed correctly")

# Keep NLTK's sentence-splitter data (used by ClipsAI) inside the virtual env.
# In AppData it can end up redirected (e.g. under the Claude app's package
# folder when started from there), and NLTK's path check then refuses to open it.
_nltk_dir = Path(sys.prefix) / "nltk_data"
os.environ.setdefault("NLTK_DATA", str(_nltk_dir))
if not (_nltk_dir / "tokenizers" / "punkt_tab").exists():
    import nltk

    _nltk_dir.mkdir(parents=True, exist_ok=True)
    for _pkg in ("punkt", "punkt_tab"):
        nltk.download(_pkg, download_dir=str(_nltk_dir), quiet=True)
