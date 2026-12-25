from enum import StrEnum


class JobKind(StrEnum):
    check_research_source = "check_research_source"
    """Checks whether a cited source still has its newest version's text, the source's
    id being the job's subject"""

    retry_research_refresh = "retry_research_refresh"
    """Sends one user's refresh of a source again until a refresh run finishes it, the
    job's subject being the user's id and the source's, as user_id:source_id"""

    sweep_research_reads = "sweep_research_reads"
    """Deletes old uncited reads, then the sources and snapshots nothing points to"""
