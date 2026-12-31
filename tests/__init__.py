"""Discover tests with descriptive module filenames rather than test_*.py."""
from pathlib import Path


def load_tests(loader, standard_tests, pattern):
    directory = Path(__file__).resolve().parent
    modules = [f"{__name__}.{path.stem}" for path in sorted(directory.glob("*.py"))
               if not path.stem.startswith("_")]
    return loader.loadTestsFromNames(modules)
