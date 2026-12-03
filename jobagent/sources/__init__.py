from . import ashby, greenhouse, lever, smartrecruiters, workable
from .base import Company, RawJob

SOURCES = {
    "greenhouse": greenhouse.fetch,
    "lever": lever.fetch,
    "ashby": ashby.fetch,
    "smartrecruiters": smartrecruiters.fetch,
    "workable": workable.fetch,
}

__all__ = ["SOURCES", "Company", "RawJob"]
