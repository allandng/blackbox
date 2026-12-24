import os

# Before any test imports blackbox: these tests check mechanics with the stub
# embedder, whether or not the real model is installed.
os.environ["BLACKBOX_MODEL_DIR"] = "/nonexistent"
