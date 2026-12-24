"""Predicted interview questions (practice material).

The library is assembled deterministically from pools of questions per category. Selection is driven by
the job description: questions whose topic the JD asks for come first and carry the JD wording as the
rationale. No question appears in more than one category. Every entry is a *prediction* for practice,
not a statement about what an employer will ask.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import BaseModel, Field

CATEGORIES: dict[str, int] = {
    "high_priority": 50,
    "advanced_technical": 50,
    "scenario": 30,
    "leadership": 25,
    "behavioral": 20,
    "troubleshooting": 20,
    "executive": 15,
    "hr": 10,
}
CATEGORY_LABELS = {
    "high_priority": "High priority", "advanced_technical": "Advanced technical", "scenario": "Scenario",
    "leadership": "Leadership", "behavioral": "Behavioural", "troubleshooting": "Troubleshooting",
    "executive": "Executive", "hr": "HR",
}
# topics the spec requires the library to cover; each maps to the question topics that satisfy it
COVERAGE: dict[str, tuple[str, ...]] = {
    "architecture": ("architecture",), "migrations": ("migration",), "production incidents": ("incident",),
    "RCA": ("rca",), "security": ("security",), "HA/DR": ("resilience",), "RPO/RTO": ("rpo_rto",),
    "FinOps": ("finops",), "ITSM": ("itsm",), "SLA": ("sla",), "leadership": ("leadership",), "vendors": ("vendor",),
    "escalation": ("escalation",), "delivery": ("delivery",), "P&L": ("pnl",), "governance": ("governance",),
    "compliance": ("compliance",), "transformation": ("transformation",), "AIOps": ("aiops",),
    "negotiation": ("negotiation",), "30/60/90-day plans": ("plan_30_60_90",),
}
# question topic -> (taxonomy topics that make it JD-relevant, knowledge key)
TOPIC_MAP: dict[str, tuple[tuple[str, ...], str | None]] = {
    "architecture": (("architecture",), "architecture_tradeoffs"), "cloud": (("azure", "aws", "gcp"), "architecture_tradeoffs"),
    "azure": (("azure",), "azure_ha_dr"), "aws": (("aws",), "aws_ha"), "gcp": (("gcp",), "gcp_ha"),
    "migration": (("migration",), "migration"), "incident": (("operations", "itsm"), "incident_rca"), "rca": (("operations", "itsm"), "incident_rca"),
    "security": (("security",), "security_zero_trust"), "resilience": (("resilience",), "azure_ha_dr"), "rpo_rto": (("resilience",), "rpo_rto"),
    "finops": (("finops",), "finops"), "itsm": (("itsm",), "itsm"), "sla": (("operations", "itsm", "customer_management"), "sla_slo"),
    "leadership": (("leadership",), "leadership_team"), "vendor": (("customer_management", "delivery"), "vendor_management"),
    "escalation": (("customer_management",), "escalation"), "delivery": (("delivery",), "delivery_management"), "pnl": (("pnl",), "pnl"),
    "governance": (("governance",), "governance"), "compliance": (("governance", "security"), "governance"),
    "transformation": (("delivery", "ai", "architecture"), "transformation"), "aiops": (("ai",), "aiops"),
    "negotiation": (("customer_management", "pnl"), "negotiation"), "plan_30_60_90": (("leadership",), "plan_30_60_90"),
    "kubernetes": (("kubernetes",), "kubernetes_platform"), "iac": (("iac",), "iac"), "devops": (("devops",), "devops"),
    "observability": (("operations",), "observability"), "operations": (("operations",), "managed_services"),
    "capacity": (("operations",), "capacity_performance"), "career": ((), None), "motivation": ((), None), "logistics": ((), None),
    "customer": (("customer_management",), "escalation"),
}

Q = tuple[str, str, str]  # topic, competency, text

HIGH: list[Q] = [
    ("career", "Self-presentation", "Walk me through your career and what brings you to this role."),
    ("motivation", "Motivation", "Why are you interested in this position and in our organisation?"),
    ("operations", "Operating model", "How would you structure a {cloud} operations function to run around the clock for enterprise customers?"),
    ("resilience", "Resilience design", "How do you design for high availability and disaster recovery on {cloud}?"),
    ("rpo_rto", "Resilience objectives", "How do you set and validate RPO and RTO for a critical workload?"),
    ("incident", "Incident leadership", "Describe how you run a major production incident from detection to closure."),
    ("rca", "Problem management", "How do you make sure a root cause analysis leads to lasting fixes?"),
    ("migration", "Migration strategy", "How would you plan and govern a large migration to {cloud}?"),
    ("security", "Security posture", "How do you establish and maintain the security posture of a multi-tenant cloud estate?"),
    ("finops", "Cost management", "How do you bring cloud spend under control without slowing delivery teams?"),
    ("itsm", "Service management", "Which ITSM processes do you consider essential for cloud operations, and how do you keep them lightweight?"),
    ("sla", "Service levels", "How do you define, measure and report SLAs for a managed service?"),
    ("leadership", "People leadership", "How do you organise and develop a large, distributed technical team?"),
    ("vendor", "Partner management", "How do you manage strategic vendors and hyperscaler relationships?"),
    ("escalation", "Customer management", "How do you handle a serious customer escalation?"),
    ("delivery", "Delivery assurance", "How do you keep a complex delivery programme on track?"),
    ("pnl", "Commercial ownership", "What has been your approach to owning and improving a P&L?"),
    ("governance", "Governance", "How do you implement cloud governance that teams actually follow?"),
    ("compliance", "Compliance", "How do you keep a cloud environment audit-ready for the standards your customers require?"),
    ("transformation", "Transformation", "How would you lead a cloud and operating model transformation here?"),
    ("aiops", "AIOps", "Where does AIOps deliver real value in operations, and where does it not?"),
    ("negotiation", "Negotiation", "How do you approach a difficult commercial negotiation with a customer or vendor?"),
    ("plan_30_60_90", "Onboarding plan", "What would your first 30, 60 and 90 days in this role look like?"),
    ("architecture", "Architecture judgement", "How do you evaluate architecture options and explain the trade-offs to non-technical stakeholders?"),
    ("kubernetes", "Container platform", "How do you run Kubernetes reliably as a shared platform?"),
    ("iac", "Automation", "What is your approach to infrastructure as code and preventing configuration drift?"),
    ("devops", "Delivery performance", "How do you improve release frequency without increasing incidents?"),
    ("observability", "Observability", "How do you design monitoring so that the team is alerted on what matters?"),
    ("operations", "Operational excellence", "Which operational metrics do you review weekly, and what do you do with them?"),
    ("customer", "Customer relationship", "How do you build trust with a new enterprise customer in the first quarter?"),
    ("leadership", "Hiring", "How do you hire and retain strong cloud engineers in a competitive market?"),
    ("operations", "Automation", "How do you decide what to automate first in an operations team?"),
    ("security", "Incident response", "How would you respond to a suspected security breach in a customer environment?"),
    ("cloud", "Multi-cloud", "When does a multi-cloud strategy make sense, and what does it cost to operate?"),
    ("delivery", "Transition", "How do you transition a new customer into steady-state managed services?"),
    ("finops", "Unit economics", "How do you show the business the value it gets for its cloud spend?"),
    ("leadership", "Stakeholders", "How do you manage expectations across customers, your leadership and your team when priorities conflict?"),
    ("resilience", "Recovery testing", "How often do you test disaster recovery, and what do you measure?"),
    ("capacity", "Capacity", "How do you plan capacity for unpredictable demand?"),
    ("architecture", "Landing zone", "What does a well-designed landing zone on {cloud} include?"),
    ("pnl", "Growth", "How would you grow the revenue of a cloud practice while protecting margin?"),
    ("operations", "Service quality", "How do you raise service quality in a team that is firefighting every day?"),
    ("governance", "Risk", "How do you identify and manage operational risk across a portfolio of customers?"),
    ("transformation", "Change management", "How do you bring an organisation with you through a major change?"),
    ("aiops", "Generative AI", "How would you introduce generative AI into operations safely?"),
    ("career", "Strengths", "What do you consider your most significant professional strength for this role?"),
    ("career", "Development areas", "Where do you still need to develop, and what are you doing about it?"),
    ("leadership", "Decision making", "How do you make a high-stakes decision when the information is incomplete?"),
    ("customer", "Value", "How do you demonstrate value to a customer beyond meeting the SLA?"),
    ("delivery", "Quality", "How do you balance speed of delivery with quality and risk?"),
    ("operations", "Knowledge", "How do you reduce dependence on a few key individuals in an operations team?"),
    ("security", "Identity", "How do you manage privileged access across many customer environments?"),
    ("itsm", "Change", "How do you manage change risk in a high-velocity environment?"),
    ("migration", "Business case", "How do you build and defend the business case for a cloud migration?"),
    ("vendor", "Licensing", "How do you optimise licensing and partner agreements?"),
    ("leadership", "Culture", "What culture do you try to build in your teams, and how?"),
    ("motivation", "Fit", "What would make you successful in this organisation, and what would hold you back?"),
    ("sla", "Reporting", "What goes into your monthly service review with a customer?"),
    ("architecture", "Standards", "How do you set architecture standards without blocking teams?"),
    ("devops", "Platform", "How do you decide what a platform team should own?"),
]

TECH: list[Q] = [
    ("azure", "Azure resilience", "Walk through an Azure design that survives the loss of an availability zone and then of a whole region."),
    ("azure", "Azure networking", "How would you design hub-and-spoke networking with secure hybrid connectivity on Azure?"),
    ("azure", "Azure identity", "How do you structure Microsoft Entra ID, role-based access and privileged identity for a large Azure estate?"),
    ("azure", "Azure governance", "How do you use management groups, Azure Policy and subscriptions to enforce guardrails?"),
    ("azure", "Azure data", "How do you choose between Azure SQL failover groups, geo-replication and backups for a transactional system?"),
    ("azure", "Azure compute", "When would you choose AKS, App Service, Container Apps or virtual machines for a workload?"),
    ("aws", "AWS resilience", "Compare pilot light, warm standby and multi-site active-active on AWS and when you would use each."),
    ("aws", "AWS organisation", "How do you structure AWS Organizations, accounts and service control policies for an enterprise?"),
    ("aws", "AWS networking", "How would you connect many VPCs and on-premises sites at scale on AWS?"),
    ("aws", "AWS data", "How do you design cross-Region data replication for a relational database on AWS, and what are the consistency implications?"),
    ("aws", "AWS security", "How do you centralise logging, detection and response across AWS accounts?"),
    ("gcp", "GCP resilience", "How do zonal, regional and global resources shape a resilient design on Google Cloud?"),
    ("gcp", "GCP organisation", "How do you organise folders, projects and IAM on Google Cloud for least privilege?"),
    ("gcp", "GCP networking", "How does a shared VPC model work and when would you use it?"),
    ("migration", "Discovery", "How do you discover and map application dependencies before a migration?"),
    ("migration", "Strategy selection", "How do you decide whether to rehost, replatform or refactor an application?"),
    ("migration", "Data migration", "How do you migrate a large database with minimal downtime?"),
    ("migration", "Cutover", "What does your cutover runbook contain, and how do you rehearse it?"),
    ("migration", "Legacy", "How do you handle legacy systems that cannot move to the cloud?"),
    ("security", "Zero trust", "How would you implement zero trust principles in a hybrid environment?"),
    ("security", "Data protection", "How do you manage encryption keys and secrets across environments?"),
    ("security", "Detection", "How do you design detection and response for cloud workloads?"),
    ("security", "Vulnerability management", "How do you run vulnerability and patch management at scale without breaking production?"),
    ("security", "Network security", "How do you segment networks and control east-west traffic in the cloud?"),
    ("kubernetes", "Cluster design", "How do you decide between a few large clusters and many small ones?"),
    ("kubernetes", "Upgrades", "How do you upgrade Kubernetes clusters with no customer impact?"),
    ("kubernetes", "Multi-tenancy", "How do you isolate tenants and control resource usage on a shared cluster?"),
    ("kubernetes", "Networking", "How do ingress, services and network policies fit together, and where do problems usually appear?"),
    ("kubernetes", "Stateful workloads", "What changes when you run stateful workloads on Kubernetes?"),
    ("iac", "State management", "How do you structure Terraform state and modules for many environments and teams?"),
    ("iac", "Pipelines", "What does a safe infrastructure pipeline look like from pull request to apply?"),
    ("iac", "Drift", "How do you detect and handle configuration drift?"),
    ("iac", "Policy as code", "How do you enforce policy as code in infrastructure pipelines?"),
    ("devops", "Release strategies", "Compare blue-green, canary and rolling deployments and when each is appropriate."),
    ("devops", "Pipeline security", "How do you secure the software supply chain in a CI/CD pipeline?"),
    ("devops", "Metrics", "How do you use delivery metrics such as lead time and change failure rate to drive improvement?"),
    ("devops", "Environments", "How do you manage environment parity and test data?"),
    ("resilience", "Data replication", "Explain synchronous and asynchronous replication and how each affects RPO and latency."),
    ("resilience", "Dependencies", "How do you design for the failure of a dependency you do not control?"),
    ("resilience", "Chaos testing", "How would you introduce failure testing into a production environment?"),
    ("resilience", "Backups", "What makes a backup strategy trustworthy?"),
    ("rpo_rto", "Tiering", "How do you tier applications by criticality and assign recovery objectives?"),
    ("finops", "Allocation", "How do you allocate shared and untagged cloud costs fairly?"),
    ("finops", "Commitments", "How do you decide the level of reserved capacity or savings plans to commit to?"),
    ("finops", "Optimisation", "Which cost optimisations do you look for first in a new estate?"),
    ("finops", "Forecasting", "How do you forecast cloud spend and explain variances?"),
    ("itsm", "CMDB", "How do you keep a configuration management database accurate in a dynamic cloud environment?"),
    ("itsm", "Major incident process", "What roles and communication rhythm do you set for a major incident?"),
    ("itsm", "Problem management", "How do you run problem management so that recurring incidents actually reduce?"),
    ("aiops", "Event correlation", "How does event correlation work, and what data does it depend on?"),
    ("aiops", "Auto-remediation", "How do you design automated remediation with appropriate guardrails?"),
    ("aiops", "Model risk", "What are the risks of using machine learning or generative models in operations, and how do you control them?"),
    ("observability", "Instrumentation", "How do you standardise logs, metrics and traces across many services?"),
    ("observability", "SLO alerting", "How do you build alerts from service level objectives?"),
    ("architecture", "Scalability", "How do you design a platform to scale from thousands to millions of users?"),
    ("architecture", "Multi-tenancy", "What are the isolation models for a multi-tenant SaaS platform and their trade-offs?"),
    ("architecture", "Integration", "How do you choose between synchronous APIs, messaging and event streaming?"),
    ("architecture", "Hybrid", "How do you design a hybrid architecture that spans data centres and cloud?"),
    ("architecture", "Data", "How do you choose data stores for a system with mixed transactional and analytical needs?"),
    ("governance", "Landing zones", "How do you design and evolve enterprise landing zones?"),
    ("compliance", "Controls", "How do you map technical controls to frameworks such as ISO 27001 or SOC 2 and collect evidence?"),
    ("compliance", "Data residency", "How do you meet data residency and sovereignty requirements in a multi-region design?"),
    ("capacity", "Performance", "How do you find and remove a performance bottleneck in a distributed system?"),
    ("capacity", "Autoscaling", "How do you tune autoscaling so it reacts in time without wasting money?"),
    ("operations", "Patching", "How do you patch thousands of servers across customers with minimal downtime?"),
    ("operations", "Runbooks", "How do you keep runbooks useful and current?"),
    ("cloud", "Portability", "How portable should workloads be across clouds, and what does portability cost?"),
]

SCENARIO: list[Q] = [
    ("resilience", "Regional failure", "Your primary cloud region becomes unavailable during business hours. Take me through the next two hours."),
    ("incident", "Major outage", "A customer's core application has been down for forty minutes and the cause is unknown. What do you do?"),
    ("escalation", "Executive escalation", "A customer's CIO calls you directly, threatening to terminate the contract after repeated incidents. How do you respond?"),
    ("migration", "Failed cutover", "A migration cutover is failing at 3 a.m. with two hours left in the window. How do you decide what to do?"),
    ("finops", "Cost overrun", "A customer's cloud bill has doubled in a month and they blame your team. How do you handle it?"),
    ("security", "Breach", "You are told that credentials for a production environment may have been exposed. What are your first actions?"),
    ("delivery", "Slipping programme", "You inherit a programme that is three months late and over budget. What do you do in the first two weeks?"),
    ("leadership", "Attrition", "Three of your most senior engineers resign in the same month. How do you respond?"),
    ("sla", "SLA breach", "You are about to miss a contractual SLA for the second month running. How do you manage it?"),
    ("vendor", "Vendor failure", "A critical vendor's outage is breaching your customer commitments. What do you do?"),
    ("pnl", "Margin pressure", "Your business unit's margin has dropped five points in two quarters. How do you diagnose and fix it?"),
    ("transformation", "Resistance", "Your operations team resists a move to automation because they fear for their jobs. How do you lead them?"),
    ("governance", "Audit finding", "An external audit raises a major finding against your environment. How do you respond?"),
    ("itsm", "Failed change", "A routine change causes a major outage. How do you handle the aftermath?"),
    ("architecture", "Disagreement", "The customer's architect insists on a design you believe is unsafe. How do you proceed?"),
    ("operations", "Alert storm", "Your team receives thousands of alerts a day and misses a real incident. How do you fix this?"),
    ("customer", "Scope dispute", "A customer says a piece of work is in scope and your contract says it is not. How do you resolve it?"),
    ("aiops", "Automation failure", "An automated remediation makes an incident worse. What do you do now and afterwards?"),
    ("kubernetes", "Platform outage", "A cluster upgrade leaves production workloads unable to schedule. How do you recover?"),
    ("compliance", "Data residency", "A customer learns their data was replicated outside the agreed geography. How do you handle it?"),
    ("negotiation", "Renewal", "A major customer demands a twenty percent price reduction at renewal. How do you prepare and respond?"),
    ("delivery", "Resource conflict", "Two customers need the same specialist team in the same week. How do you decide?"),
    ("capacity", "Demand spike", "A customer expects ten times the normal traffic next week for a campaign. How do you prepare?"),
    ("leadership", "Underperforming manager", "One of your managers is well liked but consistently misses targets. What do you do?"),
    ("security", "Ransomware", "A customer's on-premises environment is hit by ransomware and they ask for help restoring into the cloud. What is your approach?"),
    ("rpo_rto", "Data loss", "After a failover, the customer finds that ten minutes of transactions are missing. How do you handle the conversation and the fix?"),
    ("migration", "Hidden dependency", "After migrating an application, an undocumented dependency on a legacy system breaks. What do you do?"),
    ("operations", "Handover", "You take over an account where there is no documentation and the previous team has left. How do you stabilise it?"),
    ("plan_30_60_90", "New role", "You join and find the team demoralised and the largest customer unhappy. How does that change your first ninety days?"),
    ("pnl", "Investment case", "You need funding for a platform investment with a two-year payback. How do you make the case?"),
    ("rca", "Repeat incident", "The same incident has happened three times despite a root cause analysis each time. What do you change?"),
    ("vendor", "Lock-in", "Leadership asks whether you are too dependent on a single cloud provider. How do you answer?"),
    ("transformation", "Stalled adoption", "A new platform has been delivered but teams are not adopting it. How do you turn it around?"),
    ("escalation", "Internal escalation", "Your sales team has promised a customer something delivery cannot do. How do you handle it?"),
    ("devops", "Release freeze", "After several failed releases the customer wants to freeze all changes. How do you respond?"),
    ("customer", "Lost confidence", "A customer says they no longer trust your team's status reports. How do you rebuild confidence?"),
]

LEADERSHIP: list[Q] = [
    ("leadership", "Team building", "Tell me about a team you built or rebuilt. What did you change?"),
    ("leadership", "Delegation", "How do you decide what to delegate and what to keep?"),
    ("leadership", "Performance", "How do you handle an underperforming team member?"),
    ("leadership", "Developing leaders", "How do you develop your managers and successors?"),
    ("leadership", "Remote teams", "How do you lead teams spread across locations and time zones?"),
    ("leadership", "Conflict", "How do you resolve a conflict between two senior members of your team?"),
    ("leadership", "Motivation", "How do you keep a team motivated through sustained operational pressure?"),
    ("leadership", "Hard decisions", "Tell me about an unpopular decision you had to make and how you carried the team."),
    ("leadership", "Influence", "How do you influence peers and senior leaders over whom you have no authority?"),
    ("leadership", "Vision", "How do you set direction for a function and make it real for individuals?"),
    ("leadership", "Feedback", "How do you give difficult feedback to a high performer?"),
    ("leadership", "Diversity", "How do you build an inclusive team and widen your hiring pool?"),
    ("leadership", "Scaling", "What changed in how you lead as your organisation grew?"),
    ("leadership", "Accountability", "How do you create accountability without creating fear?"),
    ("leadership", "Burnout", "How do you recognise and prevent burnout in an on-call team?"),
    ("leadership", "Restructuring", "Have you had to restructure a team? How did you handle the people side?"),
    ("leadership", "Talent", "How do you identify and grow high-potential engineers?"),
    ("leadership", "Communication", "How do you communicate bad news upwards and to your team?"),
    ("leadership", "Prioritisation", "How do you prioritise when everything is urgent?"),
    ("leadership", "Learning culture", "How do you build a culture of learning after failures?"),
    ("leadership", "Cross-functional", "How do you work with sales, finance and product leaders?"),
    ("leadership", "Trust", "How do you build trust quickly with a team you have inherited?"),
    ("leadership", "Standards", "How do you raise the technical bar of a team?"),
    ("leadership", "Mentoring", "What is your approach to mentoring and coaching?"),
    ("leadership", "Empowerment", "How do you avoid becoming the bottleneck for decisions?"),
    ("leadership", "Recognition", "How do you recognise contribution in a team where much of the work is invisible when it goes well?"),
    ("leadership", "Ethics", "Tell me about a time you had to push back on something you felt was wrong."),
    ("leadership", "Succession", "If you left tomorrow, what would happen to your team?"),
    ("leadership", "Managing up", "How do you manage a manager whose priorities change frequently?"),
    ("leadership", "Leadership style", "How would your team describe your leadership style, and what would they ask you to change?"),
]

BEHAVIORAL: list[Q] = [
    ("career", "Achievement", "Tell me about the achievement you are most proud of."),
    ("career", "Failure", "Tell me about a significant failure and what you learned."),
    ("customer", "Difficult stakeholder", "Tell me about a time you turned around a difficult stakeholder relationship."),
    ("incident", "Pressure", "Describe a time you had to perform under extreme pressure."),
    ("delivery", "Ambiguity", "Tell me about a time you delivered a result with unclear requirements."),
    ("career", "Initiative", "Give an example of a time you went beyond your role to solve a problem."),
    ("leadership", "Persuasion", "Tell me about a time you changed someone's mind with data."),
    ("career", "Mistake", "Describe a mistake you made that affected a customer. What did you do?"),
    ("transformation", "Leading change", "Tell me about a change you led that people initially opposed."),
    ("career", "Learning", "Tell me about a time you had to learn a new technology or domain quickly."),
    ("delivery", "Deadline", "Describe a time you had to meet an immovable deadline."),
    ("leadership", "Disagreement", "Tell me about a time you disagreed with your manager."),
    ("customer", "Customer focus", "Give an example of a decision you made in the customer's interest that cost your organisation in the short term."),
    ("career", "Judgement", "Tell me about a time you had to choose between two good options."),
    ("operations", "Improvement", "Describe a process you improved and how you measured the result."),
    ("career", "Feedback received", "Tell me about a time you received criticism. How did you respond?"),
    ("leadership", "Collaboration", "Describe a time you worked across organisational boundaries to get something done."),
    ("pnl", "Trade-off", "Tell me about a time you had to trade cost against quality."),
    ("career", "Integrity", "Describe a situation that tested your integrity."),
    ("career", "Resilience", "Tell me about a setback and how you recovered."),
    ("delivery", "Risk taken", "Tell me about a calculated risk you took and how it turned out."),
    ("leadership", "Saying no", "Tell me about a time you said no to a senior stakeholder."),
    ("customer", "Bad news", "Describe a time you had to deliver bad news to a customer."),
    ("career", "Adaptability", "Tell me about a time your priorities changed suddenly."),
]

TROUBLE: list[Q] = [
    ("incident", "HTTP errors", "Users report intermittent HTTP 502 errors from a web application behind a load balancer. How do you troubleshoot?"),
    ("incident", "Timeouts", "An API has started returning 504 gateway timeouts under normal load. What do you check?"),
    ("kubernetes", "Crash loop", "A pod is in CrashLoopBackOff after a deployment. Walk me through your diagnosis."),
    ("kubernetes", "Pending pods", "Pods are stuck in Pending during a traffic peak. What do you look at?"),
    ("capacity", "Slow application", "An application has become slow since yesterday with no deployment. How do you find the cause?"),
    ("incident", "Database", "Database CPU is at one hundred percent and the application is timing out. What do you do?"),
    ("incident", "Connectivity", "A virtual machine cannot reach a database in another network. How do you isolate the fault?"),
    ("incident", "DNS", "Some users cannot resolve your application's hostname. How do you troubleshoot?"),
    ("incident", "Certificates", "Customers suddenly see TLS certificate errors. What are the likely causes and your steps?"),
    ("resilience", "Failover", "A database failover took thirty minutes instead of two. How do you investigate?"),
    ("resilience", "Replication lag", "Replication lag to your secondary region keeps growing. What do you check?"),
    ("incident", "Storage", "A production disk fills up every night. How do you diagnose and fix it properly?"),
    ("incident", "Memory", "A service's memory grows until it is killed. How do you find the leak?"),
    ("devops", "Pipeline", "Deployments to production have started failing intermittently in the pipeline. How do you debug it?"),
    ("iac", "Terraform", "A Terraform apply wants to destroy and recreate a production resource. What do you do?"),
    ("security", "Access", "A user reports access denied to a resource they could reach yesterday. How do you troubleshoot?"),
    ("observability", "Missing alerts", "An outage happened and no alert fired. How do you find out why?"),
    ("finops", "Cost spike", "Yesterday's cloud cost was three times the daily average. How do you find the source?"),
    ("incident", "Hybrid link", "The private link between the data centre and the cloud is dropping packets. How do you approach it?"),
    ("capacity", "Autoscaling", "Autoscaling did not add capacity during a spike. What might have gone wrong?"),
    ("incident", "Backup", "Last night's backups failed for a set of servers. How do you handle it?"),
    ("kubernetes", "Node failure", "Several nodes in a cluster report NotReady. What do you check first?"),
    ("incident", "Intermittent fault", "A fault occurs for one request in a hundred and cannot be reproduced on demand. How do you catch it?"),
    ("incident", "After patching", "After a patching cycle, a group of servers does not come back. What is your approach?"),
]

EXEC: list[Q] = [
    ("transformation", "Strategy", "What is your view of where cloud and managed services are heading in the next three years, and how should we position ourselves?"),
    ("pnl", "Business plan", "How would you build the three-year business plan for this function?"),
    ("pnl", "Investment", "Where would you invest the next unit of budget, and why?"),
    ("governance", "Risk appetite", "How do you talk to a board about technology risk?"),
    ("transformation", "Operating model", "What operating model would you put in place to scale this business?"),
    ("customer", "Account growth", "How do you turn a delivery relationship into a strategic partnership?"),
    ("aiops", "AI strategy", "What is your strategy for using AI across the services portfolio?"),
    ("finops", "Value of cloud", "How do you answer a CFO who says the cloud costs more than the data centre did?"),
    ("leadership", "Organisation design", "How would you organise the leadership team beneath you?"),
    ("vendor", "Partner strategy", "How should we think about our hyperscaler partnerships?"),
    ("security", "Board-level security", "What should an executive team understand about its cloud security exposure?"),
    ("delivery", "Portfolio", "How do you decide which offerings to build, partner for or retire?"),
    ("pnl", "Metrics", "Which five metrics would you report to the executive team each month?"),
    ("transformation", "Mergers", "How would you integrate the operations of an acquired company?"),
    ("resilience", "Business continuity", "How do you assure the executive team that the organisation can withstand a major outage?"),
    ("negotiation", "Large deal", "How do you shape and close a large multi-year managed services deal?"),
    ("leadership", "Executive presence", "How do you earn credibility with a customer's executive team?"),
    ("compliance", "Regulation", "How do you prepare the organisation for new regulation affecting cloud and data?"),
]

HR: list[Q] = [
    ("logistics", "Notice period", "What is your notice period, and how soon could you join?"),
    ("logistics", "Compensation", "What are your compensation expectations?"),
    ("logistics", "Relocation", "Are you open to relocation or regular travel?"),
    ("motivation", "Reason for change", "Why are you looking to leave your current role?"),
    ("motivation", "Career goals", "Where do you see yourself in five years?"),
    ("logistics", "Work mode", "What is your preference for office, hybrid or remote working?"),
    ("motivation", "Other processes", "Are you interviewing elsewhere, and how does this role compare?"),
    ("career", "Gaps", "Is there anything in your career history you would like to explain?"),
    ("motivation", "Values", "What do you look for in an employer?"),
    ("logistics", "References", "Could you provide references from previous managers or customers?"),
    ("motivation", "Questions for us", "What questions do you have for us?"),
    ("logistics", "Work authorisation", "Do you have the right to work in this location?"),
]

POOLS: dict[str, list[Q]] = {
    "high_priority": HIGH, "advanced_technical": TECH, "scenario": SCENARIO, "leadership": LEADERSHIP,
    "behavioral": BEHAVIORAL, "troubleshooting": TROUBLE, "executive": EXEC, "hr": HR,
}

CLOUD_LABEL = {"azure": "Azure", "aws": "AWS", "gcp": "Google Cloud"}
PERSONAL_CATEGORIES = {"behavioral", "leadership"}
MISTAKES_PERSONAL = ["Answering in general terms instead of one specific situation.", "Describing what the team did without making your own role clear.",
                     "Giving no measurable or observable result.", "Running past two minutes without a structure."]
MISTAKES_HR = ["Volunteering a figure or commitment you have not decided on.", "Criticising a current or former employer.",
               "Giving an answer that contradicts your application."]


class BankItem(BaseModel):
    category: str
    topic: str
    competency: str
    text: str
    norm_hash: str
    priority: str
    rationale: str
    requirement_keys: list[str] = Field(default_factory=list)
    knowledge_key: str | None = None
    personal: bool = False
    order: int = 0


def norm_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"[^a-z0-9]+", " ", text.lower()).strip().encode()).hexdigest()


class JDContext(BaseModel):
    title: str = ""
    employer: str = ""
    topics: list[str] = Field(default_factory=list)  # taxonomy topics the JD covers
    must_topics: list[str] = Field(default_factory=list)
    terms: dict[str, str] = Field(default_factory=dict)  # skill key -> JD wording
    requirement_keys: dict[str, list[str]] = Field(default_factory=dict)  # taxonomy topic -> requirement keys
    seniority: str | None = None

    def cloud(self) -> str:
        for c in ("azure", "aws", "gcp"):
            if c in self.must_topics:
                return CLOUD_LABEL[c]
        for c in ("azure", "aws", "gcp"):
            if c in self.topics:
                return CLOUD_LABEL[c]
        return "cloud"


def _rationale(q_topic: str, category: str, jd: JDContext) -> tuple[str, int, list[str]]:
    """(rationale text, relevance 0-3, requirement keys)."""
    tax, _ = TOPIC_MAP.get(q_topic, ((), None))
    must = [t for t in tax if t in jd.must_topics]
    any_ = [t for t in tax if t in jd.topics]
    role = f"the {jd.title} role" if jd.title else "this role"
    keys = sorted({k for t in (must or any_) for k in jd.requirement_keys.get(t, [])})[:8]
    if must:
        words = ", ".join(sorted({jd.terms.get(t, t.replace("_", " ")) for t in must}))
        return f"The job description lists {words} as a requirement for {role}.", 3, keys
    if any_:
        words = ", ".join(sorted({jd.terms.get(t, t.replace("_", " ")) for t in any_}))
        return f"The job description mentions {words}.", 2, keys
    if category in ("hr", "behavioral") or q_topic in ("career", "motivation", "logistics"):
        return "Commonly asked in interviews at this stage; not derived from the job description.", 1, []
    if category in ("leadership", "executive") and jd.seniority in ("head", "director", "vp", "avp", "cxo", "senior_manager"):
        return f"Expected at the seniority of {role}; not stated explicitly in the job description.", 2, []
    return "General preparation for a senior cloud and infrastructure role; not stated in the job description.", 0, []


def _priority(category: str, relevance: int, rank: int, quota: int) -> str:
    if category == "high_priority":
        return "critical" if relevance >= 3 or rank < max(1, quota // 5) else "high"
    if relevance >= 3:
        return "high"
    if relevance == 2:
        return "medium" if category in ("advanced_technical", "troubleshooting") else "high" if rank < quota // 4 else "medium"
    if relevance == 1:
        return "medium"
    return "low"


def build_library(jd: JDContext, config: dict[str, int] | None = None) -> list[BankItem]:
    """Select and order the library for a job description. Deterministic; unique across categories."""
    quotas = {**CATEGORIES, **{k: int(v) for k, v in (config or {}).items() if k in CATEGORIES}}
    cloud = jd.cloud()
    seen: set[str] = set()
    out: list[BankItem] = []
    order = 0
    for category, quota in quotas.items():
        if quota <= 0:
            continue
        ranked: list[tuple[int, int, Q, str, list[str]]] = []
        for i, q in enumerate(POOLS[category]):
            why, rel, keys = _rationale(q[0], category, jd)
            ranked.append((-rel, i, q, why, keys))
        ranked.sort(key=lambda r: (r[0], r[1]))
        picked: list[tuple[int, Q, str, list[str]]] = []
        # first guarantee the required coverage topics that this pool can provide, then fill by relevance
        need = {t for ts in COVERAGE.values() for t in ts}
        for rel, _i, q, why, keys in ranked:
            if len(picked) >= quota:
                break
            if q[0] in need and all(p[1][0] != q[0] for p in picked) and category in ("high_priority",):
                picked.append((-rel, q, why, keys))
        chosen = {p[1][2] for p in picked}
        for rel, _i, q, why, keys in ranked:
            if len(picked) >= quota:
                break
            if q[2] not in chosen:
                picked.append((-rel, q, why, keys))
                chosen.add(q[2])
        picked.sort(key=lambda p: -p[0])
        for rank, (rel, q, why, keys) in enumerate(picked):
            text = q[2].replace("{cloud}", cloud)
            h = norm_hash(text)
            if h in seen:
                continue
            seen.add(h)
            out.append(BankItem(
                category=category, topic=q[0], competency=q[1], text=text, norm_hash=h, priority=_priority(category, rel, rank, quota),
                rationale=why, requirement_keys=keys, knowledge_key=TOPIC_MAP.get(q[0], ((), None))[1],
                personal=category in PERSONAL_CATEGORIES or text.lower().startswith(("tell me about", "describe a time", "give an example")),
                order=order))
            order += 1
    return out


def coverage_report(items: list[BankItem] | list[dict[str, Any]]) -> dict[str, Any]:
    topics: dict[str, int] = {}
    cats: dict[str, int] = {}
    for it in items:
        t = it.topic if isinstance(it, BankItem) else it["topic"]
        c = it.category if isinstance(it, BankItem) else it["category"]
        topics[t] = topics.get(t, 0) + 1
        cats[c] = cats.get(c, 0) + 1
    covered = {name: sum(topics.get(t, 0) for t in ts) for name, ts in COVERAGE.items()}
    return {"by_category": cats, "by_topic": topics, "required_coverage": covered,
            "missing_coverage": [n for n, c in covered.items() if c == 0], "total": len(items)}


def pool_sizes() -> dict[str, int]:
    return {k: len(v) for k, v in POOLS.items()}
