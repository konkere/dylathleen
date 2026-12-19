from setuptools import __version__ as setuptools_version, setup

# Older backends silently ignore [project] and write an empty UNKNOWN-0.0.0 wheel.
if int(setuptools_version.split('.')[0]) < 61:
    raise SystemExit('Dylath-Leen requires setuptools >= 61. Build in a clean virtual environment.')

setup()
