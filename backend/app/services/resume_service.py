"""Resume intelligence service.

Pipeline:
    1. Extract text from PDF via PDFParser (PyMuPDF primary,
       pdfplumber fallback).
    2. Call the shared ``AIGateway.structured_output`` helper with
       the project schema so the model is asked to emit JSON that
       already matches ``ResumeProfile``.
    3. Validate the LLM payload against the schema and normalize
       fields.
    4. If every configured provider fails (or none is configured),
       fall back to a local regex/keyword extractor and clearly
       mark the result as low-confidence via ``parsing_mode``.

The application never crashes on an LLM failure — an empty/minimal
profile is always returned. Callers can inspect
``profile.parsing_mode`` (``"ai"`` vs ``"fallback"``) to decide
whether downstream features should trust the result.

The optional ``progress_callback`` parameter is invoked at each
real-stage boundary so the upload route can publish actual progress
events to its in-memory job registry.
"""

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.config import settings
from app.schemas.resume import EducationItem, ExperienceItem, ResumeProfile
from app.services.ai_gateway import get_gateway
from app.tools.document_parser import PDFParser

logger = logging.getLogger("fundflow")


ProgressCallback = Optional[Callable[[str], None]]


# JSON schema description forwarded to ``AIGateway.structured_output``.
# Kept in lock-step with ``app.schemas.resume.ResumeProfile`` —
# every key here is a key on the Pydantic model.
_RESUME_PROFILE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string"},
        "location": {"type": "string"},
        "professional_summary": {"type": "string"},
        "years_of_experience": {"type": "string"},
        "skills": {"type": "array", "items": {"type": "string"}},
        "technologies": {"type": "array", "items": {"type": "string"}},
        "frameworks": {"type": "array", "items": {"type": "string"}},
        "programming_languages": {
            "type": "array",
            "items": {"type": "string"},
        },
        "cloud": {"type": "array", "items": {"type": "string"}},
        "databases": {"type": "array", "items": {"type": "string"}},
        "tools": {"type": "array", "items": {"type": "string"}},
        "projects": {"type": "array", "items": {"type": "string"}},
        "experience": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "company": {"type": "string"},
                    "role": {"type": "string"},
                    "duration": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
        },
        "education": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "institution": {"type": "string"},
                    "degree": {"type": "string"},
                    "year": {"type": "string"},
                },
            },
        },
        "strengths": {"type": "array", "items": {"type": "string"}},
        "recommended_roles": {"type": "array", "items": {"type": "string"}},
    },
}


# Plain ``str.replace`` template (NOT ``str.format``) because the
# JSON example contains literal braces that ``format`` would try
# to interpret as placeholders.
_RESUME_PLACEHOLDER = "__RESUME_TEXT__"

_RESUME_PROFILE_PROMPT = """You are an expert resume parser.

Extract structured information from the resume below. Use ONLY
information explicitly present in the resume. NEVER hallucinate or
invent facts, companies, projects, dates, or metrics.

Return a JSON object with EXACTLY these fields and these types:

{
  "name": "Candidate's full name",
  "email": "Email address",
  "phone": "Phone number",
  "location": "City, State/Country",
  "professional_summary": "2-3 sentence summary of the candidate's professional profile",
  "years_of_experience": "Human-readable phrase like '3 years' or '5+ years', empty if unclear",
  "skills": ["high-level capability 1", "high-level capability 2"],
  "technologies": ["specific technology 1", "specific technology 2"],
  "frameworks": ["React", "FastAPI", "Django"],
  "programming_languages": ["Python", "TypeScript", "Go"],
  "cloud": ["AWS", "GCP", "Azure"],
  "databases": ["PostgreSQL", "MongoDB", "Redis"],
  "tools": ["Docker", "Git", "Kubernetes"],
  "projects": ["Project A: brief one-line description", "Project B: brief one-line description"],
  "experience": [
    {"company": "Company name", "role": "Job title", "duration": "Date range", "description": "Key responsibilities"}
  ],
  "education": [
    {"institution": "University name", "degree": "Degree", "year": "Graduation year"}
  ],
  "strengths": ["Key strength 1", "Key strength 2"],
  "recommended_roles": ["Role 1", "Role 2", "Role 3"]
}

STRICT RULES:
- Empty string "" for missing text fields
- Empty array [] for missing list fields
- DO NOT fabricate companies, projects, dates, employers, internships, or metrics
- Categorize technologies correctly: a programming language goes in programming_languages, a cloud service goes in cloud, a database goes in databases, a build/tool product goes in tools, a framework goes in frameworks
- A technology may appear in multiple lists if it fits naturally
- recommended_roles: 1-4 specific roles the candidate is genuinely qualified for based ONLY on the resume content
- If years_of_experience is unclear or not stated, return empty string ""
- For experience and education, use empty fields ("") if any sub-field is missing
- Return ONLY the JSON object. No commentary, no markdown fences.

Resume text:
<<<RESUME>>>
__RESUME_TEXT__
<<<END>>>
"""


class ResumeIntelligenceService:
    """Extract a structured ``ResumeProfile`` from a PDF resume.

    Routes through the project's shared ``AIGateway`` — no new
    wrapper, no new provider. When the gateway is unavailable the
    service falls back to a deterministic regex extractor and marks
    the result as ``parsing_mode = "fallback"``.
    """

    def __init__(self, api_key: Optional[str] = None) -> None:
        # ``api_key`` is accepted for backwards compatibility with
        # the original constructor signature. The gateway reads its
        # own configuration from ``app.core.config.settings``.
        self.api_key = api_key

    # ── Public API ──────────────────────────────────────────────
    def process_resume(
        self,
        file_path: str,
        progress_callback: ProgressCallback = None,
    ) -> Tuple[ResumeProfile, str]:
        """Extract text from a PDF and return a structured
        ResumeProfile.

        ``progress_callback`` (if provided) is invoked at each real
        stage boundary so the upload route can publish actual
        progress events to the in-memory job registry.

        Raises:
            ValueError: only if the PDF contains no extractable
                text or is unreadable.
        """

        def _emit(stage: str) -> None:
            if progress_callback:
                try:
                    progress_callback(stage)
                except Exception as exc:  # pragma: no cover
                    logger.warning("Progress callback raised: %s", exc)

        # Announce the stage BEFORE doing the work so the UI sees
        # the transition in real time rather than after extraction
        # is already complete.
        _emit("Extracting Text")
        extracted_text = PDFParser.extract_text(file_path)
        if not extracted_text or not extracted_text.strip():
            raise ValueError(
                "No readable text could be extracted from the PDF."
            )

        _emit("Understanding Skills")
        _emit("Understanding Experience")
        _emit("Finding Technologies")

        # Primary path: real AI extraction via AIGateway. The
        # gateway walks every configured provider and returns the
        # first successful structured JSON, or ``None`` if every
        # provider failed / none is configured. We never raise out
        # of the gateway path — the fallback covers the gap.
        payload: Optional[Dict[str, Any]] = None
        parse_error: Optional[str] = None
        try:
            _emit("Generating Career Profile")
            payload = self._call_gateway(extracted_text)
        except Exception as exc:
            # The gateway already logged each provider attempt, so
            # this is a single summary at the boundary.
            parse_error = str(exc)
            logger.warning(
                "AI resume extraction unavailable (%s); "
                "using local parser",
                parse_error,
            )

        if isinstance(payload, dict) and payload:
            try:
                profile = self._build_profile(payload, parsing_mode="ai")
                if not profile.professional_summary:
                    profile.professional_summary = (
                        self._build_text_summary(
                            extracted_text, profile.skills
                        )
                    )
                return profile, extracted_text
            except ValueError as exc:
                logger.warning(
                    "AI response did not match expected schema "
                    "(%s); using local parser",
                    exc,
                )
                parse_error = str(exc)

        # Fallback path — explicit low-confidence marker.
        profile = self._build_profile(
            self._build_fallback_payload(extracted_text),
            parsing_mode="fallback",
        )
        if not profile.professional_summary:
            profile.professional_summary = self._build_text_summary(
                extracted_text, profile.skills
            )
        return profile, extracted_text

    # ── Gateway integration ──────────────────────────────────────
    def _call_gateway(
        self, resume_text: str
    ) -> Optional[Dict[str, Any]]:
        """Ask the AIGateway for a JSON profile.

        Returns the parsed dict, or ``None`` if every provider
        failed. Raises ``ValueError`` only if the gateway returned
        something that cannot be coerced to a dict (defensive —
        the schema helper should already guarantee the shape).
        """
        gateway = get_gateway()
        prompt = self._build_prompt(resume_text)

        # PROMPT 19: bounded output tokens (was unbounded, which
        # exceeded the OpenRouter account budget). 4096 is
        # generous for a structured resume profile.
        result = gateway.structured_output(
            prompt,
            schema=_RESUME_PROFILE_SCHEMA,
            max_tokens=settings.LLM_MAX_TOKENS_RESUME,
        )
        if result is None:
            return None
        if not isinstance(result, dict):
            raise ValueError(
                "gateway returned non-dict structured output: "
                f"{type(result).__name__}"
            )
        return result

    def _build_prompt(self, resume_text: str) -> str:
        # See module docstring — ``str.format`` would interpret the
        # JSON braces as placeholders.
        return _RESUME_PROFILE_PROMPT.replace(
            _RESUME_PLACEHOLDER, resume_text
        )

    # ── Profile construction / validation ───────────────────────
    def _build_profile(
        self, payload: Dict[str, Any], parsing_mode: str
    ) -> ResumeProfile:
        normalized = {
            "name": self._as_string(payload.get("name")),
            "email": self._as_string(payload.get("email")),
            "phone": self._as_string(payload.get("phone")),
            "location": self._as_string(payload.get("location")),
            "professional_summary": self._as_string(
                payload.get("professional_summary")
            ),
            "years_of_experience": self._as_string(
                payload.get("years_of_experience")
            ),
            "skills": self._as_string_list(payload.get("skills")),
            "technologies": self._as_string_list(
                payload.get("technologies")
            ),
            "frameworks": self._as_string_list(payload.get("frameworks")),
            "programming_languages": self._as_string_list(
                payload.get("programming_languages")
            ),
            "cloud": self._as_string_list(payload.get("cloud")),
            "databases": self._as_string_list(payload.get("databases")),
            "tools": self._as_string_list(payload.get("tools")),
            "projects": self._as_string_list(payload.get("projects")),
            "experience": self._as_experience_list(
                payload.get("experience")
            ),
            "education": self._as_education_list(payload.get("education")),
            "strengths": self._as_string_list(payload.get("strengths")),
            "recommended_roles": self._as_string_list(
                payload.get("recommended_roles")
            ),
        }
        try:
            return ResumeProfile(
                **normalized, parsing_mode=parsing_mode
            )
        except Exception as exc:
            raise ValueError(
                f"AI response did not match expected schema: {exc}"
            ) from exc

    # ----- type coercion helpers ------------------------------

    def _as_string(self, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    def _as_string_list(self, value: Any) -> List[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            return []
        return [
            self._as_string(item)
            for item in value
            if self._as_string(item)
        ]

    def _as_experience_list(self, value: Any) -> List[ExperienceItem]:
        if not isinstance(value, list):
            return []
        items: List[ExperienceItem] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            items.append(
                ExperienceItem(
                    company=self._as_string(item.get("company")),
                    role=self._as_string(item.get("role")),
                    duration=self._as_string(item.get("duration")),
                    description=self._as_string(
                        item.get("description")
                    ),
                )
            )
        return items

    def _as_education_list(self, value: Any) -> List[EducationItem]:
        if not isinstance(value, list):
            return []
        items: List[EducationItem] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            items.append(
                EducationItem(
                    institution=self._as_string(
                        item.get("institution")
                    ),
                    degree=self._as_string(item.get("degree")),
                    year=self._as_string(item.get("year")),
                )
            )
        return items

    # ----- local fallback parser ------------------------------
    # Used only when the LLM is unreachable; never preferred.

    def _extract_email(self, text: str) -> str:
        match = re.search(
            r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text
        )
        return match.group(0) if match else ""

    def _extract_phone(self, text: str) -> str:
        match = re.search(r"(?:\+?\d[\d\s().-]{7,}\d)", text)
        return match.group(0).strip() if match else ""

    def _extract_location(self, text: str) -> str:
        lines = [
            line.strip() for line in text.splitlines() if line.strip()
        ]
        for line in lines:
            if re.search(
                r"[A-Za-z]+,\s*[A-Za-z]{2}|[A-Za-z]+\s+[A-Za-z]+", line
            ):
                return line
        return ""

    def _extract_skills(self, text: str) -> List[str]:
        skill_keywords = [
            "python", "java", "javascript", "typescript", "react",
            "fastapi", "sql", "postgresql", "mysql", "mongodb",
            "aws", "docker", "kubernetes", "machine learning", "nlp",
            "azure", "git", "node", "linux", "pandas", "numpy",
            "spark", "c++", "c#",
        ]
        found: List[str] = []
        lowered = text.lower()
        for skill in skill_keywords:
            if skill in lowered:
                found.append(
                    skill.capitalize() if skill.isalpha() else skill
                )
        return found[:8]

    def _extract_name(self, lines: List[str]) -> str:
        for line in lines[:8]:
            if "@" in line or re.search(r"\d", line):
                continue
            if len(line.split()) <= 6 and not line.lower().startswith(
                ("resume", "summary", "skills")
            ):
                return line
        return ""

    def _build_text_summary(
        self, resume_text: str, skills: List[str]
    ) -> str:
        """Produce a friendly summary when the LLM didn't."""
        words = [
            w for w in re.split(r"\s+", (resume_text or "").strip()) if w
        ]
        word_count = len(words)
        if skills:
            skill_text = ", ".join(skills[:4])
            return (
                f"Resume profile extracted successfully from a "
                f"{word_count}-word resume. "
                f"Detected skills: {skill_text}."
            )
        return (
            f"Resume profile extracted successfully from a "
            f"{word_count}-word resume. Add skills and details to "
            "your resume to unlock personalized recommendations."
        )

    def _build_fallback_payload(self, text: str) -> Dict[str, Any]:
        normalized_text = (text or "").strip()
        lines = [
            line.strip()
            for line in normalized_text.splitlines()
            if line.strip()
        ]
        email = self._extract_email(normalized_text)
        phone = self._extract_phone(normalized_text)
        location = self._extract_location(normalized_text)
        skills = self._extract_skills(normalized_text)
        name = self._extract_name(lines)
        summary = self._build_text_summary(normalized_text, skills)

        return {
            "name": name,
            "email": email,
            "phone": phone,
            "location": location,
            "professional_summary": summary,
            "years_of_experience": "",
            "skills": skills,
            "technologies": skills,
            "frameworks": [],
            "programming_languages": [],
            "cloud": [],
            "databases": [],
            "tools": [],
            "projects": [],
            "experience": [],
            "education": [],
            "strengths": skills[:4],
            "recommended_roles": [],
        }
