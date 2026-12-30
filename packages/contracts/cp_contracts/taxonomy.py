"""Skill, certification, role and location taxonomy shared by extraction, JD analysis and matching.

Matching is always on whole terms (word boundaries), never substrings, so that for example
"go" does not match "going" and "sap" does not match "disappear".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

# candidate-editable experience topics (specification section 4)
TOPICS = {
    "azure": "Microsoft Azure",
    "aws": "Amazon Web Services",
    "gcp": "Google Cloud",
    "migration": "Cloud migration",
    "security": "Security",
    "itsm": "IT service management",
    "finops": "FinOps",
    "kubernetes": "Kubernetes",
    "iac": "Infrastructure as code",
    "devops": "DevOps",
    "resilience": "Resilience (HA/DR)",
    "governance": "Governance and compliance",
    "customer_management": "Customer management",
    "leadership": "Leadership",
    "pnl": "P&L ownership",
    "ai": "AI and AIOps",
    "operations": "Cloud and infrastructure operations",
    "architecture": "Architecture",
    "delivery": "Delivery management",
}


@dataclass(frozen=True)
class Skill:
    key: str
    label: str
    topic: str
    synonyms: tuple[str, ...]
    kind: str = "technical"  # technical | leadership | domain


def _s(key: str, label: str, topic: str, *syn: str, kind: str = "technical") -> Skill:
    return Skill(key, label, topic, (label.lower(), *[x.lower() for x in syn]), kind)


SKILLS: list[Skill] = [
    # --- cloud platforms
    _s("azure", "Microsoft Azure", "azure", "azure", "ms azure", "azure cloud"),
    _s("aws", "AWS", "aws", "amazon web services", "aws cloud"),
    _s("gcp", "Google Cloud", "gcp", "gcp", "google cloud platform"),
    _s("oci", "Oracle Cloud", "operations", "oci", "oracle cloud infrastructure"),
    _s("multi_cloud", "Multi-cloud", "architecture", "multicloud", "multi cloud"),
    _s("hybrid_cloud", "Hybrid cloud", "architecture", "hybrid-cloud", "azure arc", "azure stack"),
    _s("landing_zone", "Landing zones", "architecture", "landing zone", "cloud adoption framework", "caf", "control tower"),
    _s("well_architected", "Well-Architected Framework", "architecture", "well architected", "waf review"),
    _s("cloud_architecture", "Cloud architecture", "architecture", "solution architecture", "solutions architecture",
       "enterprise architecture", "reference architecture"),
    # --- containers / IaC / DevOps
    _s("kubernetes", "Kubernetes", "kubernetes", "k8s", "aks", "eks", "gke", "openshift",
       "azure kubernetes service", "elastic kubernetes service"),
    _s("docker", "Docker", "kubernetes", "containers", "containerization", "containerisation"),
    _s("terraform", "Terraform", "iac", "hashicorp terraform", "opentofu"),
    _s("bicep", "Bicep / ARM", "iac", "bicep", "arm templates", "arm template"),
    _s("cloudformation", "CloudFormation", "iac", "aws cloudformation", "cdk"),
    _s("ansible", "Ansible", "iac", "ansible tower", "configuration management", "puppet", "chef"),
    _s("iac", "Infrastructure as code", "iac", "infrastructure-as-code", "iac"),
    _s("cicd", "CI/CD", "devops", "ci cd", "ci-cd", "continuous integration", "continuous delivery",
       "continuous deployment", "azure devops", "azure pipelines", "github actions", "jenkins", "gitlab ci", "argocd"),
    _s("devops", "DevOps", "devops", "devsecops", "dev ops", "platform engineering"),
    _s("gitops", "GitOps", "devops", "git ops", "flux"),
    _s("sre", "Site reliability engineering", "resilience", "sre", "site reliability", "error budgets", "slo", "slos"),
    _s("scripting", "Automation scripting", "devops", "powershell", "python", "bash", "shell scripting"),
    # --- operations
    _s("cloud_operations", "Cloud operations", "operations", "cloud ops", "cloudops", "cloud operation",
       "cloud infrastructure operations", "infrastructure operations", "it operations", "it infrastructure operations",
       "production operations", "run operations"),
    _s("managed_services", "Managed services", "operations", "managed service", "msp", "managed cloud services",
       "managed infrastructure services"),
    _s("infrastructure", "IT infrastructure", "operations", "infrastructure management", "data center", "datacenter",
       "data centre", "vmware", "virtualization", "virtualisation", "windows server", "linux", "storage and backup"),
    _s("networking", "Networking", "operations", "network", "sd-wan", "sdwan", "vpn", "expressroute", "direct connect",
       "load balancer", "load balancing", "dns", "firewall", "firewalls"),
    _s("observability", "Monitoring and observability", "operations", "monitoring", "observability", "azure monitor",
       "cloudwatch", "prometheus", "grafana", "datadog", "dynatrace", "splunk", "new relic", "app insights",
       "application insights", "log analytics"),
    _s("noc", "NOC / command centre", "operations", "noc", "network operations center", "command center",
       "command centre", "24x7 operations", "24x7 support", "24/7 operations"),
    _s("databases", "Database operations", "operations", "sql server", "postgresql", "oracle database", "mysql",
       "cosmos db", "database administration", "dba"),
    _s("sap", "SAP on cloud", "operations", "sap on azure", "sap basis", "sap hana", "s/4hana"),
    _s("m365", "Microsoft 365", "operations", "office 365", "o365", "exchange online", "intune"),
    _s("eu_c", "End-user computing", "operations", "end user computing", "euc", "vdi", "azure virtual desktop", "avd",
       "citrix"),
    # --- ITSM
    _s("itil", "ITIL", "itsm", "itil v3", "itil v4", "itil 4"),
    _s("itsm", "IT service management", "itsm", "itsm", "service management", "service delivery management"),
    _s("servicenow", "ServiceNow", "itsm", "service now", "snow", "jira service management", "bmc remedy", "remedy"),
    _s("incident_management", "Incident management", "itsm", "major incident management", "major incident",
       "incident response", "p1 incidents", "mim"),
    _s("problem_management", "Problem management and RCA", "itsm", "problem management", "root cause analysis", "rca",
       "post-incident review", "postmortem", "post-mortem"),
    _s("change_management", "Change management", "itsm", "change advisory board", "cab", "change enablement",
       "release management"),
    _s("sla_management", "SLA management", "itsm", "sla", "slas", "service level agreement", "service level agreements",
       "service levels", "kpi", "kpis", "xla"),
    # --- resilience
    _s("high_availability", "High availability", "resilience", "ha", "availability zones", "zone redundancy",
       "zone-redundant", "fault tolerance", "failover"),
    _s("disaster_recovery", "Disaster recovery", "resilience", "dr", "bcp", "bcdr", "business continuity",
       "site recovery", "azure site recovery", "asr", "rpo", "rto", "dr drill", "dr drills"),
    _s("backup", "Backup and restore", "resilience", "backup", "azure backup", "veeam", "commvault", "immutable backup"),
    # --- security / governance
    _s("cloud_security", "Cloud security", "security", "security architecture", "defender for cloud", "security hub",
       "cspm", "cwpp", "security operations", "secops", "soc"),
    _s("iam", "Identity and access management", "security", "iam", "entra id", "azure ad", "azure active directory",
       "active directory", "pim", "privileged identity", "rbac", "sso"),
    _s("zero_trust", "Zero Trust", "security", "zero-trust", "ztna", "conditional access"),
    _s("siem", "SIEM / SOAR", "security", "siem", "soar", "microsoft sentinel", "azure sentinel", "qradar"),
    _s("vulnerability_management", "Vulnerability management", "security", "patch management", "patching", "vapt",
       "hardening", "cis benchmarks", "cis benchmark"),
    _s("compliance", "Regulatory compliance", "governance", "iso 27001", "iso27001", "soc 2", "soc2", "pci dss",
       "pci-dss", "gdpr", "hipaa", "rbi guidelines", "dpdp", "audit readiness", "audits"),
    _s("governance", "Cloud governance", "governance", "azure policy", "guardrails", "governance framework",
       "it governance", "risk management", "cobit"),
    # --- FinOps
    _s("finops", "FinOps", "finops", "cloud financial management", "cloud cost management", "cost optimization",
       "cost optimisation", "cloud cost optimization", "rightsizing", "right-sizing", "reserved instances",
       "savings plans", "showback", "chargeback", "cost governance"),
    # --- migration / transformation
    _s("cloud_migration", "Cloud migration", "migration", "migration", "migrations", "cloud adoption",
       "datacenter exit", "data center exit", "lift and shift", "lift-and-shift", "rehost", "replatform", "refactor",
       "azure migrate", "application modernization", "application modernisation", "modernization", "modernisation"),
    _s("digital_transformation", "Digital transformation", "delivery", "transformation", "it transformation",
       "cloud transformation", "operating model", "target operating model"),
    # --- AI
    _s("aiops", "AIOps", "ai", "ai ops", "aiops", "predictive operations", "event correlation", "intelligent automation",
       "self-healing", "auto-remediation", "auto remediation"),
    _s("genai", "Generative AI", "ai", "genai", "gen ai", "generative ai", "llm", "llms", "azure openai", "copilot",
       "agentic ai", "ai agents", "rag"),
    _s("ml", "AI / ML platforms", "ai", "machine learning", "mlops", "artificial intelligence", "ai/ml"),
    _s("automation", "Automation", "devops", "automation", "rpa", "runbook automation", "hyperautomation"),
    # --- leadership / business
    _s("team_leadership", "Team leadership", "leadership", "people management", "people leadership", "team management",
       "leading teams", "building teams", "mentoring", "talent development", "team building", "managing teams",
       "lead a team", "led a team", "manage a team", "leadership", kind="leadership"),
    _s("stakeholder_management", "Stakeholder management", "customer_management", "cxo engagement",
       "executive stakeholder", "stakeholders", "c-level", "cxo", "senior stakeholders", "executive communication",
       kind="leadership"),
    _s("customer_management", "Customer management", "customer_management", "client management",
       "customer relationship", "client relationship", "account management", "customer success", "customer satisfaction",
       "csat", "nps", "client engagement", kind="leadership"),
    _s("vendor_management", "Vendor management", "leadership", "partner management", "oem management",
       "vendor governance", "contract management", "supplier management", "third-party management", kind="leadership"),
    _s("pnl", "P&L ownership", "pnl", "p&l", "p & l", "profit and loss", "profitability", "margin improvement",
       "revenue growth", "gross margin", kind="leadership"),
    _s("budgeting", "Budget management", "pnl", "budget", "budgeting", "opex", "capex", "cost management",
       "financial management", kind="leadership"),
    _s("delivery_management", "Delivery management", "delivery", "service delivery", "delivery leadership",
       "delivery excellence", "delivery governance", "program management", "programme management",
       "project management", "portfolio management", kind="leadership"),
    _s("presales", "Pre-sales and solutioning", "delivery", "presales", "pre-sales", "solutioning", "rfp", "rfps",
       "bid management", "proposals", kind="leadership"),
    _s("escalation_management", "Escalation management", "customer_management", "escalation", "escalations",
       "crisis management", kind="leadership"),
    _s("strategy", "Technology strategy", "leadership", "it strategy", "cloud strategy", "roadmap", "technology roadmap",
       "strategic planning", kind="leadership"),
    _s("agile", "Agile delivery", "delivery", "agile", "scrum", "safe", "kanban"),
    _s("cloud_practice", "Cloud practice building", "delivery", "cloud practice", "practice head", "center of excellence",
       "centre of excellence", "ccoe", "coe", kind="leadership"),
]

SKILL_BY_KEY = {s.key: s for s in SKILLS}


@dataclass(frozen=True)
class Cert:
    key: str
    label: str
    synonyms: tuple[str, ...]
    topic: str
    typical_validity_months: int | None = None


def _c(key: str, label: str, topic: str, *syn: str, validity: int | None = None) -> Cert:
    return Cert(key, label, (label.lower(), *[x.lower() for x in syn]), topic, validity)


CERTS: list[Cert] = [
    _c("az-900", "Microsoft Azure Fundamentals (AZ-900)", "azure", "az-900", "az 900", "azure fundamentals"),
    _c("az-104", "Microsoft Azure Administrator (AZ-104)", "azure", "az-104", "az 104", "azure administrator associate",
       "azure administrator", validity=12),
    _c("az-305", "Azure Solutions Architect Expert (AZ-305)", "azure", "az-305", "az 305", "az-303", "az-304",
       "azure solutions architect expert", "azure solutions architect", "azure architect expert", validity=12),
    _c("az-400", "Azure DevOps Engineer Expert (AZ-400)", "devops", "az-400", "az 400", "devops engineer expert",
       validity=12),
    _c("az-500", "Azure Security Engineer (AZ-500)", "security", "az-500", "az 500", "azure security engineer",
       validity=12),
    _c("az-700", "Azure Network Engineer (AZ-700)", "azure", "az-700", "az 700", validity=12),
    _c("sc-100", "Microsoft Cybersecurity Architect (SC-100)", "security", "sc-100", "sc 100", validity=12),
    _c("aws-saa", "AWS Solutions Architect – Associate", "aws", "aws certified solutions architect associate",
       "aws solutions architect associate", "saa-c03", "saa-c02", validity=36),
    _c("aws-sap", "AWS Solutions Architect – Professional", "aws", "aws certified solutions architect professional",
       "aws solutions architect professional", "sap-c02", validity=36),
    _c("aws-sysops", "AWS SysOps Administrator", "aws", "aws sysops", "soa-c02", validity=36),
    _c("gcp-pca", "Google Professional Cloud Architect", "gcp", "professional cloud architect", "gcp pca", validity=24),
    _c("cka", "Certified Kubernetes Administrator (CKA)", "kubernetes", "cka", "certified kubernetes administrator",
       validity=24),
    _c("terraform-associate", "HashiCorp Terraform Associate", "iac", "terraform associate",
       "hashicorp certified terraform associate", validity=24),
    _c("itil4", "ITIL 4 Foundation", "itsm", "itil 4 foundation", "itil foundation", "itil v3 foundation",
       "itil v4 foundation", "itil certified", "itil certification"),
    _c("itil4-mp", "ITIL 4 Managing Professional", "itsm", "itil managing professional", "itil mp", "itil expert"),
    _c("pmp", "PMP", "delivery", "project management professional", "pmp certified", "pmp certification", validity=36),
    _c("prince2", "PRINCE2", "delivery", "prince2 practitioner", "prince 2"),
    _c("togaf", "TOGAF", "architecture", "togaf 9", "togaf 10", "togaf certified"),
    _c("cissp", "CISSP", "security", "certified information systems security professional", validity=36),
    _c("cism", "CISM", "security", "certified information security manager", validity=36),
    _c("ccsp", "CCSP", "security", "certified cloud security professional", validity=36),
    _c("finops-practitioner", "FinOps Certified Practitioner", "finops", "finops certified practitioner",
       "finops practitioner", "finops certified", validity=24),
    _c("csm", "Certified ScrumMaster", "delivery", "csm", "certified scrum master", "certified scrummaster",
       validity=24),
    _c("safe", "SAFe Agilist", "delivery", "safe agilist", "leading safe", validity=12),
    _c("six-sigma", "Six Sigma", "delivery", "six sigma green belt", "six sigma black belt", "lean six sigma"),
    _c("iso27001-la", "ISO 27001 Lead Auditor", "governance", "iso 27001 lead auditor", "iso27001 la",
       "iso 27001 lead implementer", validity=36),
]
CERT_BY_KEY = {c.key: c for c in CERTS}

INDUSTRIES: dict[str, tuple[str, ...]] = {
    "it_services": ("it services", "managed services provider", "system integrator", "systems integrator",
                    "consulting", "technology services", "outsourcing", "gsi", "msp", "it consulting"),
    "bfsi": ("bfsi", "banking", "bank", "financial services", "insurance", "nbfc", "fintech", "capital markets",
             "payments"),
    "healthcare": ("healthcare", "pharma", "pharmaceutical", "life sciences", "hospital"),
    "retail": ("retail", "e-commerce", "ecommerce", "cpg", "consumer goods", "fmcg"),
    "manufacturing": ("manufacturing", "automotive", "industrial", "engineering company"),
    "telecom": ("telecom", "telecommunications", "telco"),
    "energy": ("energy", "oil and gas", "utilities", "power"),
    "media": ("media", "entertainment", "ott", "gaming"),
    "saas": ("saas", "product company", "software product", "isv", "startup"),
    "public_sector": ("government", "public sector", "psu"),
    "logistics": ("logistics", "supply chain", "shipping", "aviation", "travel"),
}

INDUSTRY_LABELS = {
    "it_services": "IT services", "bfsi": "BFSI", "healthcare": "Healthcare and life sciences",
    "retail": "Retail and consumer", "manufacturing": "Manufacturing", "telecom": "Telecom",
    "energy": "Energy and utilities", "media": "Media", "saas": "Software products",
    "public_sector": "Public sector", "logistics": "Logistics and travel",
}

# seniority ladder used by the seniority filter and by role synonym expansion
SENIORITY: list[tuple[str, tuple[str, ...]]] = [
    ("cxo", ("cio", "cto", "chief information officer", "chief technology officer", "chief digital officer")),
    ("vp", ("svp", "evp", "senior vice president", "vice president", "vp", "avp", "associate vice president",
            "assistant vice president")),
    ("head", ("head", "global head", "practice head", "country head")),
    ("director", ("senior director", "sr. director", "director", "associate director", "general manager", "gm", "agm",
                  "dgm")),
    ("principal", ("principal", "distinguished", "fellow", "enterprise architect", "chief architect")),
    ("senior_manager", ("senior manager", "sr. manager", "sr manager", "delivery manager", "program manager",
                        "programme manager", "senior architect", "lead architect")),
    ("manager", ("manager", "lead", "team lead", "architect")),
    ("individual", ("engineer", "administrator", "analyst", "consultant", "specialist", "developer")),
]
SENIORITY_RANK = {k: len(SENIORITY) - i for i, (k, _) in enumerate(SENIORITY)}

ROLE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "cloud operations head": ("head of cloud operations", "head cloud operations", "cloud ops head",
                              "head - cloud operations", "director cloud operations", "cloud operations director",
                              "head of cloud and infrastructure operations", "cloud operations leader",
                              "head of cloud infrastructure", "head cloud infrastructure operations"),
    "cloud delivery head": ("head of cloud delivery", "cloud delivery director", "delivery head cloud",
                            "head - cloud delivery", "cloud delivery leader", "director cloud delivery",
                            "head of delivery cloud"),
    "vp cloud": ("vice president cloud", "vp - cloud", "vp cloud services", "vp cloud operations",
                 "vice president cloud operations", "vp cloud engineering", "avp cloud", "vp cloud infrastructure",
                 "vice president - cloud", "vp cloud and infrastructure", "vp cloud managed services"),
    "vp managed services": ("vice president managed services", "head of managed services", "managed services head",
                            "director managed services", "avp managed services"),
    "it infrastructure director": ("director it infrastructure", "head of it infrastructure", "infrastructure head",
                                   "director infrastructure", "head infrastructure and operations"),
    "delivery head": ("head of delivery", "delivery director", "director delivery", "vp delivery"),
    "enterprise architect": ("enterprise cloud architect", "principal architect", "chief architect",
                             "principal cloud architect"),
    "azure architect": ("azure solutions architect", "azure cloud architect", "principal azure architect"),
    "multi-cloud architect": ("multi cloud architect", "multicloud architect", "cloud solutions architect"),
    "it operations head": ("head of it operations", "director it operations", "it operations director"),
    "cloud security leader": ("head of cloud security", "director cloud security", "cloud security head"),
    "cio": ("chief information officer",),
    "cto": ("chief technology officer",),
    "head of aiops": ("aiops head", "director aiops", "head - aiops"),
    "head of digital transformation": ("digital transformation head", "director digital transformation",
                                       "vp digital transformation"),
    "cloud practice head": ("head of cloud practice", "cloud practice leader", "director cloud practice"),
}

CITY_ALIASES: dict[str, tuple[str, ...]] = {
    "mumbai": ("mumbai", "bombay", "mumbai metropolitan region", "mmr", "bkc", "andheri", "powai", "thane"),
    "navi mumbai": ("navi mumbai", "airoli", "vashi", "belapur", "ghansoli", "mahape"),
    "pune": ("pune", "hinjewadi", "hinjawadi", "kharadi", "magarpatta"),
    "bengaluru": ("bengaluru", "bangalore", "whitefield", "electronic city"),
    "hyderabad": ("hyderabad", "hitec city", "hitech city", "gachibowli", "secunderabad"),
    "chennai": ("chennai",),
    "delhi ncr": ("delhi", "new delhi", "gurgaon", "gurugram", "noida", "ncr", "delhi ncr"),
    "kolkata": ("kolkata",),
    "ahmedabad": ("ahmedabad", "gandhinagar", "gift city"),
    "singapore": ("singapore",),
    "dubai": ("dubai", "uae", "abu dhabi"),
    "london": ("london", "united kingdom", "uk"),
    "united states": ("united states", "usa", "u.s.", "new york", "san francisco", "seattle", "austin", "dallas"),
}
COUNTRY_OF_CITY = {
    "mumbai": "india", "navi mumbai": "india", "pune": "india", "bengaluru": "india", "hyderabad": "india",
    "chennai": "india", "delhi ncr": "india", "kolkata": "india", "ahmedabad": "india", "singapore": "singapore",
    "dubai": "uae", "london": "uk", "united states": "usa",
}


def term_regex(terms: tuple[str, ...] | list[str]) -> re.Pattern[str]:
    alts = sorted({re.escape(t) for t in terms if t}, key=len, reverse=True)
    return re.compile(r"(?<![A-Za-z0-9+#])(?:" + "|".join(alts) + r")(?![A-Za-z0-9+#])", re.I)


@lru_cache
def skill_patterns() -> list[tuple[Skill, re.Pattern[str]]]:
    return [(s, term_regex(s.synonyms)) for s in SKILLS]


@lru_cache
def cert_patterns() -> list[tuple[Cert, re.Pattern[str]]]:
    return [(c, term_regex(c.synonyms)) for c in CERTS]


def find_skills(text: str) -> dict[str, list[tuple[int, int, str]]]:
    """Return ``{skill_key: [(start, end, matched_text), ...]}`` for every taxonomy skill in ``text``."""
    out: dict[str, list[tuple[int, int, str]]] = {}
    for skill, pat in skill_patterns():
        hits = [(mm.start(), mm.end(), mm.group(0)) for mm in pat.finditer(text)]
        if hits:
            out[skill.key] = hits
    return out


def find_certs(text: str) -> dict[str, list[tuple[int, int, str]]]:
    out: dict[str, list[tuple[int, int, str]]] = {}
    for cert, pat in cert_patterns():
        hits = [(mm.start(), mm.end(), mm.group(0)) for mm in pat.finditer(text)]
        if hits:
            out[cert.key] = hits
    return out


def find_cities(text: str) -> list[str]:
    found = []
    for city, aliases in CITY_ALIASES.items():
        if term_regex(aliases).search(text):
            found.append(city)
    return found


def find_industries(text: str) -> list[str]:
    return [k for k, terms in INDUSTRIES.items() if term_regex(terms).search(text)]


def seniority_of(title: str) -> str | None:
    t = title.lower()
    for key, terms in SENIORITY:
        if term_regex(terms).search(t):
            return key
    return None


def normalize_title(title: str) -> str:
    t = re.sub(r"[\(\[].*?[\)\]]", " ", title.lower())
    t = re.sub(r"[^a-z0-9&+/ ]+", " ", t)
    t = re.sub(r"\b(sr|snr)\b\.?", "senior", t)
    t = re.sub(r"\bvice president\b", "vp", t)
    t = re.sub(r"\b(of|the|and|for|in|at|an|a)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def expand_role(role: str) -> list[str]:
    """Role name plus its known synonyms, normalised for matching against job titles."""
    key = role.strip().lower()
    names = {key, *ROLE_SYNONYMS.get(key, ())}
    for canonical, syns in ROLE_SYNONYMS.items():
        if key in syns:
            names.update((canonical, *syns))
    return sorted({normalize_title(n) for n in names})


def title_matches_role(title: str, role: str) -> bool:
    """True when every significant word of any synonym of ``role`` occurs in ``title``."""
    words = set(normalize_title(title).split())
    for name in expand_role(role):
        parts = [w for w in name.split() if len(w) > 1]
        if parts and all(p in words for p in parts):
            return True
    return False


# words that say how senior or how broad a role is, not which field it is in
_ANY_FIELD = set("""head vp svp evp avp gm agm dgm chief officer director manager lead leader senior principal staff associate
junior assistant global regional country specialist analyst engineer consultant architect administrator developer executive
operations delivery services service management business technology technical practice program project engineering""".split())


def role_fit(title: str, roles: list[str]) -> int:
    """2: the title is one of the target roles; 1: it shares their field ("cloud"); 0: a different field."""
    if any(title_matches_role(title, r) for r in roles):
        return 2
    field = {w for r in roles for w in normalize_title(r).split() if len(w) > 1} - _ANY_FIELD
    return int(bool(field & set(normalize_title(title).split())))


def normalize_employer(name: str) -> str:
    n = name.lower().strip()
    n = re.sub(r"[.,]", " ", n)
    n = re.sub(
        r"\b(pvt|private|ltd|limited|inc|llc|llp|corp|corporation|co|company|india|technologies|technology|"
        r"solutions|services|global|group|plc|gmbh)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip() or name.lower().strip()
