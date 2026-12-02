"""Search HTTP routes — semantic search over jobs and candidates.

Every route requires a valid access token (router-level dependency). Candidate
search is additionally restricted to recruiters.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from qdrant_client import QdrantClient
from smarthire_common.enums import Role
from smarthire_common.exceptions import ValidationError

from app.dependencies import get_client_dep, get_embedder_dep, security
from app.embedder import Embedder
from app.schemas import (
    CandidateHit,
    CandidateSearchResponse,
    JobHit,
    JobSearchResponse,
)
from app.vectorstore import COLLECTION_CANDIDATES, COLLECTION_JOBS, search

router = APIRouter(
    prefix="/search",
    tags=["search"],
    dependencies=[Depends(security.get_current_identity)],
)

EmbedderDep = Annotated[Embedder, Depends(get_embedder_dep)]
ClientDep = Annotated[QdrantClient, Depends(get_client_dep)]


def _require_query(q: str) -> str:
    q = (q or "").strip()
    if not q:
        raise ValidationError("Query 'q' must not be empty.")
    return q


@router.get("/jobs", response_model=JobSearchResponse)
async def search_jobs(
    embedder: EmbedderDep,
    client: ClientDep,
    q: Annotated[str, Query()] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> JobSearchResponse:
    query = _require_query(q)
    vector = embedder.embed([query])[0]
    hits = search(COLLECTION_JOBS, vector, limit, client=client)
    results = [
        JobHit(
            id=str(h["payload"].get("id", h["id"])),
            title=h["payload"].get("title", ""),
            required_skills=h["payload"].get("required_skills", []),
            score=h["score"],
        )
        for h in hits
    ]
    return JobSearchResponse(query=query, results=results)


@router.get(
    "/candidates",
    response_model=CandidateSearchResponse,
    dependencies=[Depends(security.require_role(Role.RECRUITER))],
)
async def search_candidates(
    embedder: EmbedderDep,
    client: ClientDep,
    q: Annotated[str, Query()] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> CandidateSearchResponse:
    query = _require_query(q)
    vector = embedder.embed([query])[0]
    hits = search(COLLECTION_CANDIDATES, vector, limit, client=client)
    results = [
        CandidateHit(
            id=str(h["payload"].get("id", h["id"])),
            headline=h["payload"].get("headline", ""),
            skills=h["payload"].get("skills", []),
            score=h["score"],
        )
        for h in hits
    ]
    return CandidateSearchResponse(query=query, results=results)
