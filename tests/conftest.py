"""Keep a contributor's own .env out of the tests.

Importing gopher loads .env, so without this a local GOPHER_DIGEST_BUDGET or
GOPHER_EMBED_MODEL would change what the tests see. Runs before any test
module is imported.
"""

import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
