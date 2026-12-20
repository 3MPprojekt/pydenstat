"""Classic techniques, compiled to the ``SEQUENCE`` technique (SPEC §5.2)."""

from denstat.recipes.base import Recipe, recipes, register_recipe
from denstat.recipes.ca import CA
from denstat.recipes.cp import CP
from denstat.recipes.cv import CV
from denstat.recipes.lsv import LSV
from denstat.recipes.ocp import OCP

__all__ = ["CA", "CP", "CV", "LSV", "OCP", "Recipe", "recipes", "register_recipe"]
