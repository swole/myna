"""Keep the suite away from real user data: a throwaway data folder and fake API keys, unless the caller set them.

Runs before any test module imports myna.config, which reads MYNA_DATA_DIR once at import time.
"""
import os
import tempfile

os.environ.setdefault("MYNA_DATA_DIR", os.path.join(tempfile.gettempdir(), "myna-tests"))
os.environ.setdefault("MYNA_FAKE_KEYS", "1")  # get_key returns "test-<name>"; the Credential Manager is never read
