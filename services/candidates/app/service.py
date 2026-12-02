"""Candidates business logic. Publishes candidate.* events for read-models."""

import uuid
from datetime import UTC, datetime

from smarthire_common.documents import (
    document_kind,
    extract_experience_years,
    extract_skills,
    extract_text,
    validate_size,
)
from smarthire_common.events import (
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    TOPIC_CANDIDATE,
    EventEnvelope,
    KafkaEventPublisher,
    stage_and_commit,
)
from smarthire_common.exceptions import ConflictError, NotFoundError
from smarthire_common.pagination import Page

from app.models import Candidate, CandidateProfile, CandidateResume
from app.repository import CandidateRepository
from app.schemas import (
    CandidateCreate,
    CandidateProfileRead,
    CandidateProfileUpsert,
    CandidateRead,
    CandidateUpdate,
    ResumeRead,
)

_CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain",
}


def resume_download_path(candidate_id: uuid.UUID) -> str:
    return f"/api/v1/candidates/{candidate_id}/resume"


def _resume_read(resume: CandidateResume) -> ResumeRead:
    return ResumeRead(
        candidate_id=resume.candidate_id,
        filename=resume.filename,
        content_type=resume.content_type,
        size_bytes=resume.size_bytes,
        extracted_skills=list(resume.extracted_skills),
        extracted_experience_years=resume.extracted_experience_years,
        uploaded_at=resume.uploaded_at,
        download_url=resume_download_path(resume.candidate_id),
        text_preview=resume.text[:500],
    )


class CandidateService:
    def __init__(
        self, repository: CandidateRepository, publisher: KafkaEventPublisher
    ) -> None:
        self.repository = repository
        self.publisher = publisher

    async def register_candidate(
        self, payload: CandidateCreate, *, user_id: uuid.UUID
    ) -> CandidateRead:
        # The candidate record is keyed by the authenticated user's id: a
        # candidate "owns" exactly the record whose id is their user_id. This is
        # what makes ownership checks a simple `candidate_id == user_id` compare,
        # with no cross-service lookup.
        if await self.repository.get(user_id) is not None:
            raise ConflictError("A candidate record already exists for this user.")
        if await self.repository.get_by_email(payload.email) is not None:
            raise ConflictError(
                f"A candidate with email {payload.email} already exists."
            )
        candidate = Candidate(
            id=user_id,
            email=payload.email,
            full_name=payload.full_name,
            phone=payload.phone,
        )
        candidate = await self.repository.create(candidate)
        await self._publish_upserted(candidate)
        return CandidateRead.model_validate(candidate)

    async def get_candidate(self, candidate_id: uuid.UUID) -> CandidateRead:
        return CandidateRead.model_validate(await self._get_or_404(candidate_id))

    async def list_candidates(self, *, limit: int, offset: int) -> Page[CandidateRead]:
        items, total = await self.repository.list(limit=limit, offset=offset)
        return Page[CandidateRead](
            items=[CandidateRead.model_validate(c) for c in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def update_candidate(
        self, candidate_id: uuid.UUID, payload: CandidateUpdate
    ) -> CandidateRead:
        candidate = await self._get_or_404(candidate_id)
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(candidate, field, value)
        candidate = await self.repository.save(candidate)
        await self._publish_upserted(candidate)
        return CandidateRead.model_validate(candidate)

    async def delete_candidate(self, candidate_id: uuid.UUID) -> None:
        candidate = await self._get_or_404(candidate_id)
        await self.repository.delete(candidate)
        await stage_and_commit(
            self.repository.session,
            TOPIC_CANDIDATE,
            EventEnvelope(type=CANDIDATE_DELETED, data={"id": str(candidate_id)}),
        )

    async def upsert_profile(
        self, candidate_id: uuid.UUID, payload: CandidateProfileUpsert
    ) -> CandidateProfileRead:
        candidate = await self._get_or_404(candidate_id)
        profile = candidate.profile or CandidateProfile(candidate_id=candidate.id)
        if candidate.profile is None:
            candidate.profile = profile
        # Keep the uploaded resume's link unless the caller sets resume_url.
        keep = set() if "resume_url" in payload.model_fields_set else {"resume_url"}
        for field, value in payload.model_dump(exclude=keep).items():
            setattr(profile, field, value)
        await self.repository.save(candidate)
        # Re-emit so downstream read-models (scoring, search) pick up the skills.
        await self._publish_upserted(candidate)
        return CandidateProfileRead.model_validate(profile)

    async def get_profile(self, candidate_id: uuid.UUID) -> CandidateProfileRead:
        await self._get_or_404(candidate_id)
        profile = await self.repository.get_profile(candidate_id)
        if profile is None:
            raise NotFoundError(f"Candidate {candidate_id} has no profile yet.")
        return CandidateProfileRead.model_validate(profile)

    async def upload_resume(
        self,
        candidate_id: uuid.UUID,
        *,
        filename: str | None,
        content_type: str | None,
        data: bytes,
    ) -> ResumeRead:
        """Store a resume, parse it, and fold what it says into the profile.

        Skills found in the resume are added to the profile's skills (nothing the
        candidate typed is removed); experience is filled in only if the
        candidate left it blank. The updated profile is published, so scoring and
        the applications service's eligibility checks use it.
        """
        candidate = await self._get_or_404(candidate_id)
        kind = document_kind(filename, content_type)
        validate_size(data)
        text = extract_text(data, kind)
        skills = extract_skills(text)
        years = extract_experience_years(text)

        resume = await self.repository.put_resume(
            CandidateResume(
                candidate_id=candidate.id,
                filename=(filename or f"resume.{kind}")[:255],
                content_type=_CONTENT_TYPES[kind],
                size_bytes=len(data),
                data=data,
                text=text,
                extracted_skills=skills,
                extracted_experience_years=years,
                uploaded_at=datetime.now(UTC),
            )
        )
        profile = candidate.profile
        if profile is None:
            profile = CandidateProfile(candidate_id=candidate.id, skills=[])
            candidate.profile = profile
        profile.skills = list(dict.fromkeys([*(profile.skills or []), *skills]))
        if profile.experience_years is None and years is not None:
            profile.experience_years = years
        profile.resume_url = resume_download_path(candidate.id)
        await self.repository.save(candidate)
        await self._publish_upserted(candidate)  # one commit: resume, profile, event
        return _resume_read(resume)

    async def get_resume(self, candidate_id: uuid.UUID) -> CandidateResume:
        await self._get_or_404(candidate_id)
        resume = await self.repository.get_resume(candidate_id)
        if resume is None:
            raise NotFoundError(f"Candidate {candidate_id} has not uploaded a resume.")
        return resume

    async def _get_or_404(self, candidate_id: uuid.UUID) -> Candidate:
        candidate = await self.repository.get(candidate_id)
        if candidate is None:
            raise NotFoundError(f"Candidate {candidate_id} not found.")
        return candidate

    async def _publish_upserted(self, candidate: Candidate) -> None:
        # Enrich the payload with profile data so downstream read-models
        # (scoring, search) can act without calling back into this service.
        profile = candidate.profile
        # Part B (ai-assistant): truncated resume text for summaries / guidance.
        resume = await self.repository.get_resume(candidate.id)
        await stage_and_commit(
            self.repository.session,
            TOPIC_CANDIDATE,
            EventEnvelope(
                type=CANDIDATE_UPSERTED,
                data={
                    "id": str(candidate.id),
                    "email": candidate.email,
                    "full_name": candidate.full_name,
                    "skills": list(profile.skills) if profile else [],
                    "experience_years": profile.experience_years if profile else None,
                    "headline": profile.headline if profile else None,
                    "bio": profile.bio if profile else None,
                    "resume_text": resume.text[:20_000] if resume else None,
                },
            ),
        )
