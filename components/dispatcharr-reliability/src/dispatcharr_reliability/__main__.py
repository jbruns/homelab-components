import os
import sys

from dispatcharr_reliability.app import main

sys.exit(main(sys.argv[1:], os.environ))
