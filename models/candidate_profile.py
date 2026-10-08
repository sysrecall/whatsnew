"""Candidate profile. Stored as JSON in Blob Storage so it can be edited without a deploy."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Education(BaseModel):
    model_config = ConfigDict(extra="forbid")
    degree: str = ""
    field: str = ""
    institution: str = ""
    year: int | None = None


class CandidateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Free-text summary. Paste the contents of the old profile.md here (or use
    # `scripts/profile_from_markdown.py`) - it is given to the model verbatim.
    about: str = ""

    skills: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    experience_years: dict[str, float] = Field(default_factory=dict)  # {"python": 4, "total": 5}
    education: list[Education] = Field(default_factory=list)

    current_location: str = ""
    target_locations: list[str] = Field(default_factory=list)
    preferred_work_mode: list[str] = Field(default_factory=list)  # remote|hybrid|onsite

    work_authorization: list[str] = Field(default_factory=list)  # e.g. ["US citizen"]
    visa_requirements: list[str] = Field(default_factory=list)  # e.g. ["needs H-1B sponsorship"]
    requires_visa_sponsorship: bool | None = None

    preferred_roles: list[str] = Field(default_factory=list)
    excluded_roles: list[str] = Field(default_factory=list)  # title keywords => hard reject
    preferred_companies: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)  # hard reject
    industries: list[str] = Field(default_factory=list)

    minimum_salary: int | None = None
    salary_currency: str = "USD"
    seniority_target: list[str] = Field(default_factory=list)  # junior|mid|senior...

    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    def profile_hash(self) -> str:
        """Changes whenever the profile changes => triggers fresh evaluations, not reuse."""
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()[:16]

    def for_prompt(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_defaults=True)
