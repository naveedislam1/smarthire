"""Search API schemas."""

from pydantic import BaseModel


class JobHit(BaseModel):
    id: str
    title: str
    required_skills: list[str] = []
    score: float


class CandidateHit(BaseModel):
    id: str
    headline: str
    skills: list[str] = []
    score: float


class JobSearchResponse(BaseModel):
    query: str
    results: list[JobHit]


class CandidateSearchResponse(BaseModel):
    query: str
    results: list[CandidateHit]
