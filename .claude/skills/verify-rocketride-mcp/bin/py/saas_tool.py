"""Run a SaaS extension module as __main__, e.g. `engine saas_tool.py extension.saas.tools.migrate --url ...`."""

import os
import runpy
import sys

sys.path.insert(0, os.environ['RRV_SAAS_SRC'])
module = sys.argv[1]
sys.argv = [module, *sys.argv[2:]]
runpy.run_module(module, run_name='__main__', alter_sys=True)
