"""MCP tools and the daemon's shared input validation schema."""

S = {"type": "string"}
INTEGER = {"type": "integer"}
A = {"type": "array", "items": S}
TOOLS = {}


def enum(*values):
    return dict(type="string", enum=list(values))


def tool(name, desc, required="", **fields):
    req = required.split()
    props = {k: fields.get(k, S) for k in req}
    props.update(fields)
    TOOLS[name] = dict(
        name=name,
        description=desc,
        inputSchema=dict(type="object", properties=props, required=req, additionalProperties=False),
    )


tool("status", "List projects, configured backend and queue counts.")
tool(
    "capabilities",
    "Read the selected model and available reasoning efforts. Live mode queries Codex.",
)
tool(
    "gpu_probe",
    "Check the explicitly configured SSH worker, GPU memory, utilization and disk space.",
)
tool(
    "project_register",
    "Register a user-approved project under the local home. Use a short ASCII project key, absolute root and globally unique request_id.",
    "project request_id root goal",
)
tool("project_brief", "Resume a project with recent decisions and pending reviews.", "project")
tool(
    "submit_task",
    "Delegate asynchronously. Choose effort by quality, give a reason and acceptance checks. Default read-only. workspace-write uses a copy of listed files. Dependencies are work IDs.",
    "project request_id prompt effort effort_reason acceptance",
    sandbox=enum("read-only", "workspace-write"),
    files=A,
    depends_on=A,
    acceptance=A,
    role=S,
)
tool(
    "prepare_experiment",
    "Freeze a Python entry, explicit files, argument list and expected small outputs for review. No upload or execution. Optional source_work_id points to accepted writable work.",
    "project request_id entry files outputs goal",
    files=A,
    outputs=A,
    args=A,
    depends_on=A,
    min_free_mib=INTEGER,
    source_work_id=S,
)
tool(
    "run_experiment",
    "Submit a reviewed manifest for remote execution with its exact digest. Review code and upload scope first. Never runs training locally.",
    "work_id request_id digest review",
)
tool(
    "list_work", "List recent work in a project, optionally filtered by state.", "project", state=S
)
tool(
    "inspect_work",
    "Read work, report or remote receipt. Positive tail requests remote log lines.",
    "work_id",
    tail=INTEGER,
)
tool(
    "claim_events",
    "Claim unresolved events for five minutes. Review remains pending until decide.",
    "project",
)
tool(
    "decide",
    "Accept or reject after verifying evidence. To rework a task provide a fresh request_id, prompt, effort and effort_reason.",
    "work_id verdict reason",
    verdict=enum("accept", "reject", "rework"),
    prompt=S,
    effort=S,
    effort_reason=S,
    request_id=S,
)
tool(
    "record_decision",
    "Record an evidence-based decision, including negative results and remaining uncertainty.",
    "project request_id conclusion evidence next_step",
    evidence=A,
)
tool(
    "control",
    "Pause or resume project dispatch. Cancel or reconcile a specific work_id. Reconcile checks remote state without resubmitting.",
    "project action",
    action=enum("pause", "resume", "cancel", "reconcile"),
    work_id=S,
)
