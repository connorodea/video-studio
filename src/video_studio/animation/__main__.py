"""`python -m video_studio.animation ...`: the animation CLI alone (the render image runs this)."""

import sys

from video_studio.animation.cli import main

sys.exit(main())
