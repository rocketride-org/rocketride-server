import os

from depends import depends
from rocketlib import IGlobalBase

# Installs requirements.txt when the node starts. Listing a package there is not enough on its own.
depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))


class IGlobal(IGlobalBase):
    pass
