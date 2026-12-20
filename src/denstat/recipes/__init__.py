"""Classic techniques, compiled to the ``SEQUENCE`` technique (SPEC §5.2)."""

from denstat.recipes.base import Recipe, recipes, register_recipe
from denstat.recipes.ca import CA
from denstat.recipes.ccd import CCD
from denstat.recipes.cp import CP
from denstat.recipes.cv import CV
from denstat.recipes.lsv import LSV
from denstat.recipes.ocp import OCP
from denstat.recipes.pad import PAD
from denstat.recipes.pulse import DPV, NPV, SWV

__all__ = [
    "CA",
    "CCD",
    "CP",
    "CV",
    "DPV",
    "LSV",
    "NPV",
    "OCP",
    "PAD",
    "SWV",
    "Recipe",
    "recipes",
    "register_recipe",
]
