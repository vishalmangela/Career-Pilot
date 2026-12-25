"""Registry of the 30 agent capabilities.

Every capability is a typed, independently configurable unit. A capability never decides
authorisation, scoring or state changes with a model: those stay in deterministic code
(``cp_policies``). The model, when one is configured and permitted, only enhances wording or
classification and its output is validated before use.

Tools are named, typed functions from the allow-list below. There is no shell, SQL or generic network
tool, and no tool can approve an external action or grant a permission.
"""

from __future__ import annotations

from typing import Any, Literal

from cp_contracts import Route
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- tool allow-list

TOOLS: dict[str, str] = {
    "facts.read_verified": "Read the caller's verified, disclosure-approved career facts",
    "facts.propose": "Propose unverified facts extracted from an uploaded document (never verifies them)",
    "documents.read_pages": "Read parsed page text of the caller's own documents",
    "jobs.read": "Read the caller's imported jobs and JD revisions",
    "jobs.import": "Create or update jobs from an authorised source connector",
    "matches.write": "Store a deterministic score result",
    "resumes.draft": "Create a draft resume revision from verified facts",
    "letters.draft": "Create a draft cover-letter revision from verified facts",
    "exports.validate": "Re-extract exported files and compare them with the source content",
    "applications.read": "Read the caller's applications and their timelines",
    "applications.transition": "Request a state change (validated by the state machine)",
    "approvals.request": "Create a pending approval for the candidate to decide",
    "email.draft": "Create an e-mail draft (never sends)",
    "email.read": "Read synchronised messages of the caller's mailbox",
    "followups.schedule": "Schedule or cancel follow-up reminders within policy limits",
    "calendar.write": "Create or update interview calendar entries",
    "research.read": "Read employer research items with their sources and dates",
    "salary.read": "Read sourced salary data points",
    "retrieval.search": "Tenant-, user- and application-scoped keyword and vector search",
    "cases.read_verified": "Read verified case-library entries with confidentiality applied",
    "questions.write": "Store predicted practice questions",
    "session.memory": "Read and update short-term context of the active interview session",
    "speech.transcribe": "Transcribe consented audio through the configured speech adapter",
    "analytics.read": "Read aggregate metrics computed from actual records",
    "policy.evaluate": "Evaluate a policy revision against records (no side effects)",
    "knowledge.read": "Read the sourced technical knowledge pack",
}

FORBIDDEN_TOOLS = {"shell", "sql", "http.request", "approvals.decide", "rbac.grant", "secrets.read"}


class Capability(BaseModel):
    key: str
    name: str
    description: str
    group: Literal["career", "operations", "interview"]
    inputs: dict[str, str]
    outputs: dict[str, str]
    tools: list[str]
    route: Route
    engine: Literal["deterministic", "hybrid"] = "hybrid"
    # hybrid = deterministic engine always runs; a permitted model may refine the result
    model_default: bool = True  # hybrid only: whether the model refinement is on before the account configures it
    timeout_s: float = 30
    retries: int = 1
    budget_per_run: float = 0.05
    sensitive: bool = False  # sensitive capabilities are routed by privacy first
    prompt_version: str = "v1"

    def schema(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _c(key: str, name: str, group: str, description: str, inputs: dict[str, str], outputs: dict[str, str],
       tools: list[str], route: Route, **kw: Any) -> Capability:
    unknown = [t for t in tools if t not in TOOLS]
    if unknown:
        raise ValueError(f"{key}: unknown tools {unknown}")
    return Capability(key=key, name=name, group=group, description=description, inputs=inputs, outputs=outputs,
                      tools=tools, route=route, **kw)


CAPABILITIES: list[Capability] = [
    # ---- career ------------------------------------------------------------------------------
    _c("career_orchestration", "Career orchestration", "career",
       "Plans which capabilities run for a request and merges their results; never calls more than the "
       "plan needs and never performs external actions itself.",
       {"intent": "str", "application_id": "uuid?"}, {"plan": "list[step]", "results": "dict"},
       ["applications.read", "jobs.read", "policy.evaluate"], Route.COST, model_default=False, timeout_s=20),
    _c("profile_extraction", "Profile extraction", "career",
       "Extracts source-traceable facts (page, excerpt, confidence) from uploaded documents as unverified.",
       {"document_id": "uuid"}, {"facts": "list[fact]", "conflicts": "list[conflict]"},
       ["documents.read_pages", "facts.propose"], Route.PRIVACY, sensitive=True, timeout_s=60),
    _c("job_discovery", "Job discovery", "career",
       "Imports jobs from authorised feeds, alert e-mails, pasted descriptions and spreadsheets, then "
       "deduplicates them.",
       {"source_id": "uuid?", "items": "list[raw_job]?"}, {"imported": "int", "duplicates": "int", "updated": "int"},
       ["jobs.import", "jobs.read"], Route.COST, engine="deterministic", timeout_s=120),
    _c("jd_analysis", "JD analysis", "career",
       "Parses a job description into typed requirements, hard gates and unknowns; flags embedded instructions.",
       {"jd_revision_id": "uuid"}, {"requirements": "list[requirement]", "injection_flags": "list"},
       ["jobs.read"], Route.COST, timeout_s=30),
    _c("matching", "Matching", "career",
       "Scores a job against verified facts with configurable weights, unknown weight and hard gates.",
       {"job_id": "uuid"}, {"score": "float", "band": "str", "eligibility": "str", "components": "list"},
       ["jobs.read", "facts.read_verified", "matches.write"], Route.COST, engine="deterministic", timeout_s=15),
    _c("resume_writing", "Resume writing", "career",
       "Composes a resume variant where every claim links to verified, disclosure-approved facts.",
       {"variant": "str", "length": "str", "job_id": "uuid?"}, {"resume_revision_id": "uuid", "unsupported": "list"},
       ["facts.read_verified", "jobs.read", "resumes.draft"], Route.QUALITY, sensitive=True, timeout_s=60,
       budget_per_run=0.25),
    _c("ats_validation", "ATS validation", "career",
       "Re-extracts DOCX and PDF exports, compares essential fields and reading order, blocks broken exports.",
       {"resume_revision_id": "uuid"}, {"status": "ok|blocked", "problems": "list"},
       ["exports.validate"], Route.COST, engine="deterministic", timeout_s=60),
    _c("cover_letters", "Cover letters", "career",
       "Writes a personalised cover letter from verified facts and the pinned JD terms.",
       {"job_id": "uuid"}, {"cover_letter_revision_id": "uuid", "unsupported": "list"},
       ["facts.read_verified", "jobs.read", "letters.draft"], Route.QUALITY, sensitive=True, timeout_s=60,
       budget_per_run=0.15),
    _c("applications", "Applications", "career",
       "Prepares the application package and questionnaire answers and requests approval; cannot approve.",
       {"application_id": "uuid"}, {"package": "dict", "review_items": "list", "approval_id": "uuid?"},
       ["applications.read", "applications.transition", "approvals.request"], Route.PRIVACY,
       engine="deterministic", sensitive=True, timeout_s=30),
    _c("recruiter_communication", "Recruiter communication", "career",
       "Drafts recruiter e-mails for authorised contacts; validates recipient, employer, role and attachment.",
       {"application_id": "uuid", "kind": "str"}, {"message_id": "uuid", "validation": "dict"},
       ["applications.read", "facts.read_verified", "email.draft", "approvals.request"], Route.QUALITY,
       sensitive=True, timeout_s=45, budget_per_run=0.1),
    # ---- operations --------------------------------------------------------------------------
    _c("inbox_classification", "Inbox classification", "operations",
       "Classifies inbound messages (receipt, shortlist, interview, assessment, document request, "
       "rejection, offer, bounce, opt-out) and matches them to an application; ambiguous matches go to review.",
       {"message_id": "uuid"}, {"classification": "str", "confidence": "float", "match": "dict"},
       ["email.read", "applications.read"], Route.COST, timeout_s=20),
    _c("follow_ups", "Follow-ups", "operations",
       "Schedules follow-ups on business days within limits and cancels them on reply, rejection, closure, "
       "opt-out, permanent bounce or limit.",
       {"application_id": "uuid"}, {"scheduled": "list[datetime]", "cancelled": "int"},
       ["applications.read", "followups.schedule", "email.draft"], Route.COST, engine="deterministic", timeout_s=20),
    _c("interview_preparation", "Interview preparation", "operations",
       "Builds the application workspace: pinned documents, research with sources, skill gaps and rounds.",
       {"application_id": "uuid"}, {"workspace_id": "uuid", "skill_gaps": "list"},
       ["applications.read", "jobs.read", "facts.read_verified", "research.read", "calendar.write"],
       Route.QUALITY, timeout_s=60),
    _c("interview_coaching", "Interview coaching", "operations",
       "Runs mock rounds with probing follow-ups and coordinates the live coaching panel with explicit consent.",
       {"session_id": "uuid"}, {"turns": "int", "state": "str"},
       ["session.memory", "retrieval.search", "cases.read_verified"], Route.LATENCY, timeout_s=15),
    _c("salary_intelligence", "Salary intelligence", "operations",
       "Summarises sourced salary data with currency and date; never invents figures.",
       {"role": "str", "location": "str?"}, {"range": "dict?", "sources": "list", "sample_size": "int"},
       ["salary.read", "jobs.read"], Route.COST, engine="deterministic", timeout_s=15),
    _c("skill_gaps", "Skill gaps", "operations",
       "Compares JD requirements with verified evidence and lists gaps and unknowns.",
       {"job_id": "uuid"}, {"gaps": "list", "unknowns": "list"},
       ["jobs.read", "facts.read_verified"], Route.COST, engine="deterministic", timeout_s=15),
    _c("employer_research", "Employer research", "operations",
       "Maintains employer research items; each item carries its source and as-of date.",
       {"employer_id": "uuid"}, {"items": "list[sourced_item]"},
       ["research.read", "jobs.read"], Route.QUALITY, timeout_s=45),
    _c("career_analytics", "Career analytics", "operations",
       "Computes funnel, conversion and cost metrics from actual records with denominators and sample sizes.",
       {"period": "str"}, {"metrics": "dict", "method": "dict"},
       ["analytics.read"], Route.COST, engine="deterministic", timeout_s=30),
    _c("factual_qa", "Factual QA", "operations",
       "Rejects personal claims that are not supported by verified, disclosure-approved facts.",
       {"text": "str"}, {"ok": "bool", "problems": "list"},
       ["facts.read_verified"], Route.PRIVACY, engine="deterministic", sensitive=True, timeout_s=10),
    _c("policy_enforcement", "Policy enforcement", "operations",
       "Deterministic guard for approvals, caps, schedules and the emergency stop. Not model driven.",
       {"action": "dict"}, {"allowed": "bool", "reasons": "list"},
       ["policy.evaluate", "applications.read"], Route.PRIVACY, engine="deterministic", timeout_s=5, retries=0),
    # ---- interview ---------------------------------------------------------------------------
    _c("interview_context", "Interview context", "interview",
       "Assembles application-scoped context (JD, submitted resume, cases, research) for a session.",
       {"application_id": "uuid"}, {"context_revision": "str", "sources": "list"},
       ["applications.read", "jobs.read", "facts.read_verified", "cases.read_verified", "retrieval.search"],
       Route.LATENCY, engine="deterministic", timeout_s=10),
    _c("question_prediction", "Question prediction", "interview",
       "Builds the practice question library with JD rationale and coverage checks; labelled as predictions.",
       {"application_id": "uuid", "config": "dict"}, {"created": "int", "coverage": "dict"},
       ["jobs.read", "facts.read_verified", "knowledge.read", "questions.write"], Route.QUALITY, timeout_s=120,
       budget_per_run=0.5),
    _c("speech_recognition", "Speech recognition", "interview",
       "Transcribes consented audio with the configured adapter and applies technical vocabulary correction.",
       {"audio": "pcm16", "language": "str"}, {"segments": "list", "interim": "str"},
       ["speech.transcribe"], Route.LATENCY, sensitive=True, timeout_s=20),
    _c("intent_detection", "Intent detection", "interview",
       "Detects explicit, implied, multi-part and follow-up questions and resolves them against the discussion.",
       {"utterance": "str", "session_id": "uuid"}, {"questions": "list", "is_follow_up": "bool"},
       ["session.memory"], Route.LATENCY, timeout_s=5),
    _c("answer_generation", "Answer generation", "interview",
       "Streams grounded talking points, an expanded explanation, a relevant case and likely follow-ups.",
       {"question": "str", "format": "str", "language": "str"}, {"points": "list", "answer": "str", "evidence": "list"},
       ["retrieval.search", "cases.read_verified", "facts.read_verified", "knowledge.read", "session.memory"],
       Route.LATENCY, sensitive=True, timeout_s=12, budget_per_run=0.05),
    _c("scenario_retrieval", "Scenario retrieval", "interview",
       "Retrieves the closest verified case; when none fits it returns an explicitly hypothetical scenario.",
       {"question": "str"}, {"case": "dict?", "hypothetical": "bool"},
       ["cases.read_verified", "retrieval.search"], Route.LATENCY, engine="deterministic", timeout_s=5),
    _c("technical_validation", "Technical validation", "interview",
       "Checks technical statements against the sourced knowledge pack and flags contradictions.",
       {"text": "str"}, {"issues": "list", "references": "list"},
       ["knowledge.read", "session.memory"], Route.QUALITY, timeout_s=10),
    _c("session_memory", "Session memory", "interview",
       "Keeps short-term session context (architecture, constraints, choices, open issues) apart from "
       "approved long-term memory.",
       {"session_id": "uuid", "turn": "dict"}, {"state": "dict"},
       ["session.memory"], Route.PRIVACY, engine="deterministic", sensitive=True, timeout_s=3, retries=0),
    _c("performance_evaluation", "Performance evaluation", "interview",
       "Scores answers on correctness, relevance, clarity, duration, repetition, leadership, communication "
       "and missing topics with evidence.",
       {"session_id": "uuid"}, {"overall": "float", "scores": "dict", "evidence": "list"},
       ["session.memory", "knowledge.read", "facts.read_verified"], Route.QUALITY, timeout_s=60),
    _c("learning_plans", "Learning plans", "interview",
       "Generates weak-area drills, spaced repetition and a daily practice plan from evaluation results.",
       {"feedback_id": "uuid"}, {"drills": "list", "schedule": "list"},
       ["questions.write", "session.memory"], Route.COST, engine="deterministic", timeout_s=20),
]

BY_KEY: dict[str, Capability] = {c.key: c for c in CAPABILITIES}

if len(CAPABILITIES) != 30 or len(BY_KEY) != 30:  # pragma: no cover - import-time guard
    raise RuntimeError("the capability registry must contain exactly 30 unique capabilities")
for _cap in CAPABILITIES:  # pragma: no cover - import-time guard
    if FORBIDDEN_TOOLS & set(_cap.tools):
        raise RuntimeError(f"{_cap.key} declares a forbidden tool")


class ToolCall(BaseModel):
    """A typed tool invocation requested by a capability."""

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


def authorise_tool(agent_key: str, call: ToolCall, permitted_override: list[str] | None = None) -> tuple[bool, str]:
    """Deterministic tool gate. A capability may only call tools on its own allow-list (a tenant may
    narrow the list, never widen it)."""
    cap = BY_KEY.get(agent_key)
    if cap is None:
        return False, "unknown capability"
    if call.tool in FORBIDDEN_TOOLS or call.tool not in TOOLS:
        return False, f"tool '{call.tool}' does not exist for agents"
    allowed = set(cap.tools)
    if permitted_override is not None:
        allowed &= set(permitted_override)
    if call.tool not in allowed:
        return False, f"tool '{call.tool}' is not permitted for {agent_key}"
    return True, "ok"
