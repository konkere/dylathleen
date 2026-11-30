import os

from dylathleen.api.paths import CONFIG_DIR
from dylathleen.commons import resource

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = f'{CONFIG_DIR}/snap.yml'


def get_icon_path() -> str:
    return resource.get_path('img/snap.svg', ROOT_DIR)
