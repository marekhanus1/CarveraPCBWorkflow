import os
import sys

# make `import carvera_web` work when running `pytest carvera_web/tests` from the repo root or from carvera_web/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
