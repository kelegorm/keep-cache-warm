#!/usr/bin/env python3
"""Left as a no-op on purpose: keep-cache-warm no longer has a Stop hook.

Sessions started before 1.1.0 loaded their hook settings at start and keep running this file after every turn,
with `asyncRewake`. Were it gone, `python3` would exit 2, which `asyncRewake` takes as "wake the model", and
those sessions would wake one another turn after turn. So it stays, reads nothing and exits 0.
"""

import sys

sys.exit(0)
