"""``python -m pipewright``: the same as the ``pipewright`` command."""

import sys

from .cli.main import main

sys.exit(main())
