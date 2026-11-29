"""Vercel entry point: the FastAPI app as one Python serverless function (routes /api/*; the React build is static)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api import app  # noqa: E402,F401
