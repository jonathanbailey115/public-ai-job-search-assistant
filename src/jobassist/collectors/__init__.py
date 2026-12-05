"""Job posting collectors. Each one turns a public, read-only feed into Posting objects."""

from .ashby import collect_ashby, parse_ashby
from .base import Fetcher, detect_board
from .greenhouse import collect_greenhouse, parse_greenhouse
from .icims import collect_icims, parse_icims_list
from .lever import collect_lever, parse_lever
from .searches import (
    collect_adzuna,
    collect_jsearch,
    collect_usajobs,
    parse_adzuna,
    parse_jsearch,
    parse_usajobs,
)
from .simplify import SIMPLIFY_READMES, collect_simplify, parse_simplify_readme
from .workday import collect_workday, parse_workday_list

__all__ = [
    "Fetcher", "detect_board", "SIMPLIFY_READMES",
    "collect_ashby", "parse_ashby",
    "collect_greenhouse", "parse_greenhouse",
    "collect_lever", "parse_lever",
    "collect_simplify", "parse_simplify_readme",
    "collect_workday", "parse_workday_list", "collect_icims", "parse_icims_list",
    "collect_adzuna", "parse_adzuna", "collect_jsearch", "parse_jsearch",
    "collect_usajobs", "parse_usajobs",
]
