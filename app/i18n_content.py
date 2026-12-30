"""Bilingual (RU / EN) request language detection and content localization overlays.

Seeded system rows (reference dictionaries, RBAC roles, notification types,
scenario shapes, system prompts, help articles, release notes, and dashboard
starter widgets) store Russian labels in PostgreSQL by default. When a client
requests English via ``X-Lang: en`` (or ``Accept-Language: en...``), API GET
handlers use the helpers in this module to overlay idiomatic English copy
without mutating admin-customized records.
"""

from __future__ import annotations

import copy
from typing import Any

from fastapi import Request

from app.releases import RELEASES


def pick_request_lang(request: Request | None) -> str:
    """Resolve request language (``"en"`` or ``"ru"``).

    Priority:
      1. ``X-Lang`` header (explicit UI language selector).
      2. ``Accept-Language`` header (API / CLI callers when ``X-Lang`` is absent).
      3. Default ``"ru"``.
    """
    if request is None:
        return "ru"

    x_lang = (request.headers.get("X-Lang") or "").strip().lower()
    if x_lang:
        prefix = x_lang[:2]
        if prefix in ("en", "ru"):
            return prefix

    accept = (request.headers.get("Accept-Language") or "").strip().lower()
    if accept:
        # Inspect comma-separated language ranges in order
        for part in accept.split(","):
            tag = part.split(";", 1)[0].strip()
            if tag.startswith("en"):
                return "en"
            if tag.startswith("ru"):
                return "ru"

    return "ru"


def has_cyrillic(value: str | None) -> bool:
    if not value:
        return False
    return any("\u0400" <= ch <= "\u04ff" for ch in value)


# ── Reference dictionary English overlays ────────────────────────────────────
# Keyed by (table_key, code) -> (en_name, en_description)

REF_EN: dict[str, dict[str, tuple[str, str]]] = {
    "defect-statuses": {
        "open": ("Open", "Detected by the agent and awaiting QA triage"),
        "confirmed": ("Confirmed", "Reproduced and confirmed by a QA engineer"),
        "in_progress": ("In progress", "Handed off to engineering for a fix"),
        "resolved": ("Resolved", "Fix verified and closed"),
        "false_positive": ("False positive", "Not an actual application defect"),
        "wont_fix": ("Won't fix", "Accepted decision not to fix"),
    },
    "defect-priorities": {
        "urgent": (
            "Urgent",
            "Fix immediately. Blocks a release or affects an active incident.",
        ),
        "high": (
            "High",
            "Schedule in the current sprint. Noticeable user pain, not a blocker.",
        ),
        "medium": (
            "Medium",
            "Default priority. Scheduled into the team's regular backlog.",
        ),
        "low": (
            "Low",
            "Minor impact for most users. Addressed when capacity permits.",
        ),
    },
    "defect-severities": {
        "blocker": (
            "Blocker",
            "Application crash or primary user flow cannot be completed.",
        ),
        "critical": (
            "Critical",
            "Core feature malfunctions or causes data loss.",
        ),
        "major": (
            "Major",
            "Significant deviation from specification, but a workaround exists.",
        ),
        "minor": (
            "Minor",
            "Minor UX/UI issue that does not impair functionality.",
        ),
        "trivial": (
            "Trivial",
            "Typos, spacing glitches, or isolated cosmetic issues.",
        ),
    },
    "defect-kinds": {
        "functional": (
            "Functional",
            "Feature behaves incorrectly or fails to execute an action",
        ),
        "ui": (
            "UI / Layout",
            "Overlapping elements, clipped text, or broken layout",
        ),
        "validation": (
            "Input validation",
            "Form accepts invalid input or rejects valid data",
        ),
        "navigation": (
            "Navigation",
            "Dead-end screen, broken back action, or wrong screen transition",
        ),
        "performance": (
            "Performance",
            "UI freeze, slow response, or infinite loading indicator",
        ),
        "crash": (
            "Crash",
            "Application crash or blank screen",
        ),
        "spec_mismatch": (
            "Spec mismatch",
            "Observed behavior contradicts knowledge-base specification",
        ),
        "infra_noise": (
            "Infrastructure noise",
            "Test environment or network outage unrelated to the application",
        ),
        "layout": ("Layout issue", "Broken element alignment or visual overflow"),
        "network": ("Network error", "Failed or timed-out HTTP request"),
        "other": ("Other", "Uncategorized issue"),
    },
    "exploration-modes": {
        "ai": (
            "AI Only",
            "AI thoughtfully chooses and verifies every step like a human QA engineer",
        ),
        "hybrid": (
            "Hybrid",
            "Combines smart AI guidance with fast automated coverage of app sections",
        ),
        "mc": (
            "Fast traversal",
            "High-speed automated clicking across available controls without AI calls",
        ),
    },
    "run-statuses": {
        "pending": ("Queued", "Waiting for an available worker"),
        "queued": ("Queued", "Waiting for an available worker"),
        "running": ("Running", "Agent is actively exploring the application"),
        "completed": ("Completed", "Exploration completed successfully"),
        "failed": ("Failed", "Run interrupted by a device or environment error"),
        "cancelled": ("Cancelled", "Stopped by user"),
    },
    "app-statuses": {
        "draft": ("Draft", "Draft bundle prior to moderation submission"),
        "pending": ("Pending review", "Awaiting administrator review"),
        "approved": ("Published", "Available in the App Store"),
        "rejected": ("Rejected", "Returned for revision"),
    },
    "llm-providers": {
        "llama_cpp": (
            "Local llama.cpp (GGUF)",
            "Local GGUF model inference on Metal / CUDA",
        ),
        "openai_compat": (
            "OpenAI-compatible API",
            "External or enterprise vLLM / Ollama / LM Studio server",
        ),
        "perception_http": (
            "Visual perception service",
            "Dedicated HTTP computer-vision and classification service",
        ),
    },
    "app-categories": {
        "integration": ("Integration", ""),
        "automation": ("Automation", ""),
        "visualization": ("Visualization", ""),
        "utility": ("Utility", ""),
    },
    "action-types": {
        "tap": ("Tap", "Tap a UI element"),
        "click": ("Click", "Click a UI element"),
        "tap_at": (
            "Tap at coordinates",
            "Tap at screen coordinates (x, y) when a visible control has no accessibility identifier (e.g., PIN keypad digits or canvas buttons).",
        ),
        "input": ("Enter text", "Fill a text field"),
        "type": ("Enter text", "Fill a text field"),
        "enter_text": (
            "Type into focused field",
            "Type text into the currently focused field when the keyboard is open or the input has no accessibility identifier.",
        ),
        "swipe": ("Swipe", "Swipe in a direction"),
        "scroll": ("Scroll", "Scroll the screen"),
        "long_press": ("Long press", "Press and hold an element"),
        "wait": ("Wait", "Pause between actions"),
        "assert": ("Assert", "Check element or text presence"),
        "back": ("Back", "System Back button"),
        "navigate": ("Navigate", "Navigate to target screen"),
        "right_click": ("Right click", "Right mouse click"),
        "double_click": ("Double click", "Double mouse click"),
    },
    "test-data-types": {
        "auth": ("Authentication", ""),
        "payment": ("Payments", ""),
        "personal": ("Personal data", ""),
        "general": ("General", ""),
    },
    "platforms": {
        "ios": ("iOS", ""),
        "android": ("Android", ""),
        "desktop": ("Desktop", ""),
        "web": ("Web", ""),
    },
}


def localize_ref_label(table_key: str, code: str | None, name: str | None, lang: str) -> str:
    """Translate a reference label when ``lang == 'en'`` and current text is Russian."""
    if lang != "en":
        return name or code or "—"
    entry = REF_EN.get(table_key, {}).get((code or "").strip().lower())
    if entry and (not name or has_cyrillic(name)):
        return entry[0]
    return name or (entry[0] if entry else (code or "—"))


def localize_ref_item(table_key: str, obj: Any, lang: str) -> dict[str, Any]:
    """Convert an ORM reference object (or dict) into a dict with EN overlay if requested."""
    if isinstance(obj, dict):
        data = dict(obj)
    else:
        data = {
            col.name: getattr(obj, col.name)
            for col in obj.__table__.columns
        }
    if lang != "en":
        return data

    code = str(data.get("code") or "").strip().lower()
    entry = REF_EN.get(table_key, {}).get(code)
    if not entry:
        return data

    en_name, en_desc = entry
    if en_name and has_cyrillic(str(data.get("name") or "")):
        data["name"] = en_name
    if "description" in data and en_desc and has_cyrillic(str(data.get("description") or "")):
        data["description"] = en_desc
    return data


# ── Roles ────────────────────────────────────────────────────────────────────

ROLES_EN: dict[str, tuple[str, str]] = {
    "viewer": ("Viewer", "Read-only access to exploration runs and results"),
    "tester": (
        "QA Engineer",
        "Create and launch runs, manage scenarios and test data",
    ),
    "moderator": ("Moderator", "Manage workspace members and workspace settings"),
    "admin": (
        "Administrator",
        "Full access to all platform sections and system settings",
    ),
}


def localize_role_dict(data: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang != "en":
        return data
    out = dict(data)
    entry = ROLES_EN.get(str(out.get("code") or "").strip().lower())
    if entry:
        if has_cyrillic(out.get("name")):
            out["name"] = entry[0]
        if has_cyrillic(out.get("description")):
            out["description"] = entry[1]
    return out


# ── Notification types ───────────────────────────────────────────────────────

NOTIFICATION_TYPES_EN: dict[str, tuple[str, str, str | None]] = {
    "workspace_invite": (
        "Workspace invitation",
        "Sent when a user is invited to join a workspace.",
        'Invitation to "{workspace_name}"',
    ),
    "run_completed": (
        "Run completed",
        "Exploration finished — either completed or failed.",
        "Run {run_title} completed",
    ),
    "defect_found": (
        "Defect detected",
        "The agent detected an Urgent or High priority defect.",
        "{priority}: {defect_title}",
    ),
    "system": (
        "System announcement",
        "General platform notification.",
        None,
    ),
}


def localize_notification_type_dict(data: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang != "en":
        return data
    out = dict(data)
    entry = NOTIFICATION_TYPES_EN.get(str(out.get("code") or "").strip().lower())
    if entry:
        en_name, en_desc, en_tpl = entry
        if has_cyrillic(out.get("name")):
            out["name"] = en_name
        if has_cyrillic(out.get("description")):
            out["description"] = en_desc
        if en_tpl and has_cyrillic(out.get("template")):
            out["template"] = en_tpl
    return out


# ── Scenario shapes ──────────────────────────────────────────────────────────

SCENARIO_SHAPES_EN: dict[str, tuple[str, str]] = {
    "start": ("Start", "Scenario entry point. Exactly one is required."),
    "end": ("End", "Scenario exit point. Multiple end nodes are allowed."),
    "action": (
        "Action",
        "Tap, enter text, swipe, or check an element on the current screen.",
    ),
    "decision": (
        "Condition",
        "Branch execution based on expressions on outgoing edges.",
    ),
    "wait": ("Pause", "Wait for a specified number of milliseconds."),
    "screen_check": (
        "Verify screen",
        "Match the current screen against an AI description.",
    ),
    "sub_scenario": (
        "Linked scenario",
        "Execute another scenario and return to this point.",
    ),
    "loop_back": (
        "Loop back",
        "Return to the start of a loop. Used together with a back-edge.",
    ),
    "group": (
        "Group",
        "Visual container. Drag nodes inside to group a logical block.",
    ),
    "goal": (
        "Goal",
        "High-level natural-language objective. The agent autonomously decides how to achieve it based on the current screen.",
    ),
}

_SHAPE_ATTR_LABELS_EN: dict[str, str] = {
    "Тип действия": "Action type",
    "Элемент": "Element",
    "Значение": "Value",
    "Ожидаемый результат": "Expected result",
    "Описание экрана": "Screen description",
    "Подпись узла": "Node label",
    "Длительность (мс)": "Duration (ms)",
    "Сценарий": "Scenario",
    "Максимум итераций": "Max iterations",
    "Название группы": "Group name",
    "Что должен сделать агент": "What the agent should accomplish",
    "Признак достижения цели (опционально)": "Completion criteria (optional)",
    "Лимит шагов": "Step limit",
}


def localize_scenario_shape_dict(data: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang != "en":
        return data
    out = dict(data)
    entry = SCENARIO_SHAPES_EN.get(str(out.get("code") or "").strip().lower())
    if entry:
        if has_cyrillic(out.get("name")):
            out["name"] = entry[0]
        if has_cyrillic(out.get("description")):
            out["description"] = entry[1]
    attrs = out.get("attributes")
    if isinstance(attrs, list):
        new_attrs = []
        for a in attrs:
            if isinstance(a, dict):
                ac = dict(a)
                lbl = ac.get("label")
                if isinstance(lbl, str) and lbl in _SHAPE_ATTR_LABELS_EN:
                    ac["label"] = _SHAPE_ATTR_LABELS_EN[lbl]
                new_attrs.append(ac)
            else:
                new_attrs.append(a)
        out["attributes"] = new_attrs
    return out


# ── System prompts ───────────────────────────────────────────────────────────

SYSTEM_PROMPTS_EN: dict[str, tuple[str, str]] = {
    "goal_decide.user": (
        "Goal node — dynamic user turn",
        "User message rendered on every step of a goal node. Substitutes goal text, step number, screen elements, history, and test_data.",
    ),
    "goal_decide.system": (
        "Goal node — system instruction",
        "System prompt for the LLM on each goal-node step. Defines the JSON response contract, value_source rules, PII non-fabrication policy, and few-shot format.",
    ),
}


def localize_system_prompt_dict(data: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang != "en":
        return data
    out = dict(data)
    entry = SYSTEM_PROMPTS_EN.get(str(out.get("code") or "").strip())
    if entry:
        if has_cyrillic(out.get("name")):
            out["name"] = entry[0]
        if has_cyrillic(out.get("description")):
            out["description"] = entry[1]
    return out


# ── Help Portal (Sections & Seeded Articles) ─────────────────────────────────

HELP_SECTION_LABELS_EN: dict[str, str] = {
    "getting_started": "Getting started",
    "runs": "Exploration runs",
    "scenarios": "Scenarios",
    "apps": "App Store",
    "admin": "Administration",
    "api": "API & integrations",
    "troubleshooting": "Troubleshooting",
}

HELP_ARTICLES_EN: dict[str, dict[str, str]] = {
    "welcome": {
        "title": "Getting started with Markov",
        "excerpt": "What the platform does and how to launch your first exploration run.",
        "body_md": (
            "**Markov** is an autonomous mobile application exploration and QA platform.\n\n"
            "How to run your first test:\n\n"
            "1. Create a workspace or join an existing team workspace.\n"
            "2. Open **Runs** and click **New run**.\n"
            "3. Upload an application build (`.app.zip`, `.ipa`, or `.apk`).\n"
            "4. Choose a target simulator/emulator device and exploration mode.\n"
            "5. Click **Start** — the agent autonomously explores screens and detects defects.\n\n"
            "Explore the remaining guides in this portal to master scenarios, test data, and triage."
        ),
    },
    "roles": {
        "title": "Roles and access permissions",
        "excerpt": "Administrator, QA Engineer, and Viewer — what each role can access.",
        "body_md": (
            "Markov ships with built-in system roles and supports custom RBAC roles.\n\n"
            "- **Administrator** — full platform access, including users, LLM models, devices, and dictionaries.\n"
            "- **QA Engineer** — create and launch runs, build scenarios, manage test data, and triage defects.\n"
            "- **Viewer** — read-only access to runs, state graphs, and reports.\n\n"
            "Manage roles under **Users → Roles** (requires administrator permissions)."
        ),
    },
    "new-run": {
        "title": "How to start an exploration run",
        "excerpt": "A walkthrough of every option in the New Run dialog.",
        "body_md": (
            "Click **New run** in the **Runs** section.\n\n"
            "### Required settings\n"
            "1. **App build** — `.app.zip` / `.ipa` for iOS or `.apk` for Android.\n"
            "2. **Device** — pick one of the simulator/emulator configurations enabled by your administrator.\n"
            "3. **Exploration mode** — AI Only, Monte Carlo, or Hybrid (**Hybrid** is recommended by default).\n"
            "4. **Max steps** — maximum number of actions the agent performs before stopping.\n\n"
            "### Optional settings\n"
            "- **Scenarios** — select warm-up or targeted user flows to execute before free exploration.\n"
            "- **Baseline snapshot** — start instantly from a pre-authenticated simulator session.\n"
            "- **Property-Based Testing** — systematically fuzz and validate form inputs.\n\n"
            "Live screen streaming, step timeline, and discovered screens update in real time on the run progress page."
        ),
    },
    "run-modes": {
        "title": "Exploration modes: AI Only, Monte Carlo, Hybrid",
        "excerpt": "How the three traversal engines differ and when to choose each.",
        "body_md": (
            "- **AI Only** — on every step, the multi-agent LLM pipeline evaluates the screen and selects the next action. Deepest semantic reasoning, higher latency.\n"
            "- **Monte Carlo (MC)** — rapid structural graph traversal prioritizing unvisited UI states without LLM calls.\n"
            "- **Hybrid** — uses fast structural traversal on familiar screens and invokes AI prioritization on newly discovered screens. Recommended for daily QA."
        ),
    },
    "scenarios": {
        "title": "What are scenarios?",
        "excerpt": "Repeatable pre-exploration flows and natural-language goal graphs.",
        "body_md": (
            "A **scenario** defines a repeatable sequence or flowchart of actions and high-level AI goals. "
            "The agent executes scenarios either as a standalone test or as a warm-up (for example, signing in) before autonomous exploration.\n\n"
            "### Example\n"
            "```\n"
            "1. Enter +7 (987) 654-32-10 into the \"Phone\" field\n"
            "2. Tap \"Continue\"\n"
            "3. Enter 1234 into \"SMS code\"\n"
            "4. Tap \"Sign in\"\n"
            "```\n\n"
            "Manage scenarios in **Scenarios** and reference secrets or variables from **Test data**."
        ),
    },
    "install-app": {
        "title": "Installing extensions from the App Store",
        "excerpt": "Browse the extension catalog, install into a workspace, and configure integrations.",
        "body_md": (
            "The **App Store** lets workspace owners and moderators install integrations (such as Jira or GenAI) and custom tools.\n\n"
            "How to install:\n\n"
            "1. Open **App Store** in the sidebar.\n"
            "2. Search by keyword or filter by category.\n"
            "3. Click **Install** — the extension appears under **Workspace Apps**.\n"
            "4. Open the extension's settings (🔧) and fill in required connection fields.\n\n"
            "Only workspace owners, moderators, or platform administrators can install or remove extensions."
        ),
    },
    "upload-bundle": {
        "title": "Uploading a custom extension bundle",
        "excerpt": "ZIP archive layout, manifest schema, and moderation workflow.",
        "body_md": (
            "Uploading custom extensions requires the `apps.upload` permission.\n\n"
            "### ZIP archive structure\n"
            "```\n"
            "/manifest.json         metadata, UI slots, settings schema, event hooks\n"
            "/frontend/             static assets rendered inside a sandboxed iframe\n"
            "/logic/                optional server-side Python handlers\n"
            "/logo.png              extension icon (required)\n"
            "/cover.jpg             hero cover image (optional)\n"
            "/screenshots/          gallery images for the store listing\n"
            "/README.md             rendered on the extension detail page\n"
            "```\n\n"
            "Uploaded bundles enter **Pending review** status until an administrator (`apps.moderate`) approves or rejects them."
        ),
    },
    "rbac": {
        "title": "Managing roles and permissions (RBAC)",
        "excerpt": "System roles, custom role hierarchies, and fine-grained permission scopes.",
        "body_md": (
            "Permissions in Markov follow the `resource.action` naming convention "
            "(for example, `runs.create`, `defects.edit`, `apps.upload`).\n\n"
            "Roles bundle permissions into reusable profiles. Built-in roles (`admin`, `tester`, `viewer`) "
            "cannot be deleted, and administrators can create custom roles tailored to their organization.\n\n"
            "Configure roles under **Users → Roles**."
        ),
    },
    "api-auth": {
        "title": "API authentication",
        "excerpt": "How to obtain and pass Bearer JWT tokens for HTTP API requests.",
        "body_md": (
            "All API endpoints (except `/auth/jwt/login` and public asset mounts) require an `Authorization: Bearer <token>` header.\n\n"
            "Obtain an access token:\n\n"
            "```bash\n"
            "curl -X POST https://markov.example.com/auth/jwt/login \\\n"
            "  -H 'Content-Type: application/x-www-form-urlencoded' \\\n"
            "  -d 'username=you@example.com&password=...'\n"
            "```\n\n"
            "The JSON response contains `access_token` (valid for ~24 hours). "
            "Browse the interactive OpenAPI specification under **Settings → API**."
        ),
    },
    "slow-runs": {
        "title": "Why is my exploration run slow?",
        "excerpt": "Checklist for diagnosing slow step throughput during mobile exploration.",
        "body_md": (
            "Common causes:\n\n"
            "1. **AI Only mode** — every action waits for LLM inference. Switch to **Hybrid** or **Monte Carlo** for faster coverage.\n"
            "2. **Host CPU/GPU contention** — iOS Simulator, Android Emulator, and local GGUF models share host compute. Check `Activity Monitor`.\n"
            "3. **Slow staging backend** — the agent waits for network spinners and screen transitions inside the app under test.\n"
            "4. **High step limit** — start with 100–200 steps for smoke runs and scale up for overnight regression.\n\n"
            "If the issue persists, submit a ticket using the feedback form at the bottom of the Help portal."
        ),
    },
    "iframe-401": {
        "title": "Store extension fails with 401 Unauthorized",
        "excerpt": "Resolving iframe asset authentication errors on older extension versions.",
        "body_md": (
            "If opening an installed store extension shows `401 Unauthorized`, "
            "your workspace is running an older bundle version whose iframe required a Bearer header on static files.\n\n"
            "Update the extension under **Workspace Apps → Updates**. "
            "In v2.0.1 and newer, static assets load from `/app-bundles/` while API calls use a short-lived installation token."
        ),
    },
}


def localize_help_article_dict(data: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang != "en":
        return data
    out = dict(data)
    tr = HELP_ARTICLES_EN.get(str(out.get("slug") or "").strip())
    if not tr:
        return out
    if has_cyrillic(out.get("title")):
        out["title"] = tr["title"]
    if "excerpt" in out and (out.get("excerpt") is None or has_cyrillic(out.get("excerpt"))):
        out["excerpt"] = tr["excerpt"]
    if "body_md" in out and has_cyrillic(out.get("body_md")):
        out["body_md"] = tr["body_md"]
    return out


# ── Release Notes (English translations by version) ──────────────────────────

RELEASE_NOTES_EN: dict[str, dict[str, str]] = {
    **{item["version"]: item["en"] for item in RELEASES},
    "0.17.4": {
        "title": "Dashboard animations and report tables",
        "excerpt": "Charts now update smoothly. In a graph node, scroll the table sideways to see the element ID.",
        "body_md": (
            "- **Dashboard.** Daily bars and app totals animate when you open the dashboard or change the date range. ApexCharts widgets animate changes in values. With Reduce Motion enabled, charts show the final values immediately.\n"
            "- **On phones,** date labels no longer overlap. Recent runs make it easier to tell the app name from its identifier.\n"
            "- **Screens and transitions.** The details and start buttons now line up. On narrow screens, the tables stack vertically.\n"
            "- **Graph node.** Scroll horizontally with a gesture, the on-screen arrows or the arrow keys. Home and End take you to the first and last columns.\n"
            "- **Local runs.** When the agent stops sending frames, the web app immediately checks the run status with the server."
        ),
    },
    "0.17.3": {
        "title": "Help editor",
        "excerpt": "Administrators can create and edit articles in two languages.",
        "body_md": "In Help, choose New article or open an article and select Edit. Check the formatting in Preview before publishing.",
    },
    "0.17.2": {
        "title": "Mac agent update",
        "excerpt": "The agent now skips voting and accepting terms during exploration.",
        "body_md": "Update the agent in Computers. We also fixed feedback search and workspace name updates in the web app.",
    },
    "0.17.1": {
        "title": "Personal keys and connected computers",
        "excerpt": "Manage computers and keys in your profile. Review what the provider will receive before starting a run.",
        "body_md": (
            "## What's new in v0.17.1\n\n"
            "- Manage connected computers and assign models to roles in your profile.\n"
            "- Administrators can set personal key policies globally and for workspaces, groups and users.\n"
            "- Before starting a run on a shared Mac, review the terms for using your key or continue without it.\n"
        ),
    },
    "0.17.0": {
        "title": "Devices and app builds",
        "excerpt": "Test multiple versions of an app on the same emulator.",
        "body_md": (
            "- Your workspace shares cloud devices. Only you can see your local devices.\n"
            "- Choose an installed build or install a new one alongside it.\n"
            "- Reset the selected build before a run without affecting the others."
        ),
    },
    "0.16.12": {
        "title": "Core & 'AI Only' (11 Models + 2 Algorithmic Roles) Speedup, Native Metal Multi-Model Router & Warm Android Pipeline",
        "excerpt": "Accelerated iOS & Android execution, mapped all 13 local 'AI Only' roles 1-to-1 across 11 unique Western models (8 Metal GGUF + 3 MPS Perception) and 2 algorithmic modules, and resolved 17 input, screenshot, and settle regressions.",
        "body_md": (
            "## What's new in v0.16.12\n\n"
            "- **13 roles (11 unique models + 2 algorithmic roles, strictly 1-to-1) on Apple Silicon** — `MarkovAgent.app` automatically supervises `llama-server --models-preset` (`-fa on --cache-reuse 256`, 8 GGUF role models on `:8080`) alongside the Apple MPS perception service (`:8090`, DeBERTa v3 + SigLIP 2 + OmniParser v2) and 2 algorithmic modules over the in-process `memory://` bus.\n"
            "- **Batched `SafetyGuard` (24→1 call/screen) & persistent HTTP keep-alive pool** — eliminated background safety queue contention against `PLANNER`, added cross-screen semantic safety caching, and fast-pathed `DYNAMIC_PERCEIVER` and `GROUNDING_VERIFIER`.\n"
            "- **2.6× faster iOS AXe & `ScenarioRunner` on complex apps** — reused settled native AX snapshots, routed `describe-ui --point` over persistent `AxeServe` (`~50 ms` vs `830 ms`), eliminated false-positive WebView scans on native screens with background `ScrollArea` containers, and fixed double-typing and `screenshot_max_dim` overrides.\n"
            "- **Faster Android pipeline** — low-latency `UiAutomator2` settings, raw XML `page_source` deduplication cache, and opt-in warm Appium session pooling."
        ),
    },
    "0.16.11": {
        "title": "Local demo runs on Mac",
        "excerpt": "The web app shows how many demo runs you have left this month.",
        "body_md": (
            "- Demo users get five runs per month. Select a build on your Mac and explore it locally.\n"
            "- You can save your personal OpenAI key in macOS Keychain."
        ),
    },
    "0.16.10": {
        "title": "New Markov icon and sample reports",
        "excerpt": "The Mac agent has a new icon. The website now includes ten sample testing scenarios.",
        "body_md": (
            "- The Dock shows the new app icon and the menu bar uses a monochrome version.\n"
            "- Choose an industry on the website and open a sample report without signing up."
        ),
    },
    "0.16.9": {
        "title": "Run status in the Mac agent",
        "excerpt": "The Mac agent makes it easier to distinguish a lost connection from a stopped run.",
        "body_md": (
            "- Updated the active run window and streaming indicator in both light and dark mode.\n"
            "- The agent asks for confirmation before you quit during a run."
        ),
    },
    "0.16.8": {
        "title": "A new look for the Mac agent",
        "excerpt": "The app now uses a Liquid Glass design.",
        "body_md": (
            "Updated the window layout and panel styling in the macOS agent."
        ),
    },
    "0.16.7": {
        "title": "Custom Domains markovagent.app / app.markovagent.app, macOS 27.3 Liquid Glass Landing & Unified 'AI Only' Terminology",
        "excerpt": "Migrated to markovagent.app (landing), app.markovagent.app (web console), and api.markovagent.app (cloud API), redesigned the landing page in the native macOS 27.3 Liquid Glass aesthetic, and unified 'AI Only' mode naming.",
        "body_md": (
            "## What's new in v0.16.7\n\n"
            "- **Custom domains `markovagent.app` & `markovagent.dev`** — the product landing page now lives at `https://markovagent.app` (with automatic redirects from `markovagent.dev`), the web console runs at `https://app.markovagent.app` (and `https://cloud.markovagent.app`), and the cloud API + `MarkovAgent.app` preset point to `https://api.markovagent.app`.\n"
            "- **macOS 27.3 Liquid Glass landing page** — styled 1:1 with the native client's Figma Liquid Glass design language, including behind-glass aurora refraction, translucent glass panels, and an interactive multi-tab replica of `MarkovAgent.app`.\n"
            "- **Unified 'AI Only' terminology** — standardized mode naming across web, macOS, and runner profiles (*Core Only* / *Compact AI* / *AI Only · 13 Roles*)."
        ),
    },
    "0.16.6": {
        "title": "Bilingual Product Landing Page on markov.artel-ai.dev & Unified Markov Brand Identity",
        "excerpt": "Launched the public bilingual product showcase featuring the 13-role AI pipeline, macOS hardware tiers, and 1-click MarkovAgent.app download, with clean standalone Markov 'M' branding across all interfaces.",
        "body_md": (
            "## What's new in v0.16.6\n\n"
            "- **Product landing page (`/` & `/welcome`)** — responsive bilingual (RU / EN) Light & Dark showcase highlighting autonomous state-graph exploration, the 13-role Western AI pipeline, tiered `MarkovAgent.app` profiles for Apple Silicon Macs, and Cloud vs Air-Gapped On-Premise deployment.\n"
            "- **Clean standalone Markov brand mark** — consistent product branding across the interface and built-in extensions while preserving the signature color palette."
        ),
    },
    "0.16.5": {
        "title": "Refined Cloud Sign-In Card Layout & Automatic Default Workspace Provisioning",
        "excerpt": "Balanced vertical spacing and rounded accent geometry on the sign-in screen, eliminated cold-load CSS flashes, and added automatic default workspace provisioning on fresh cloud deployments.",
        "body_md": (
            "## What's new in v0.16.5\n\n"
            "- **Crisp, flash-free sign-in card** — balanced vertical rhythm across email, password, and sign-in controls, clipped the top accent bar cleanly inside rounded corners, added comfortable icon spacing, and kept the boot splash active until interface styles finish mounting.\n"
            "- **Automatic cloud workspace readiness** — fresh cloud deployments now automatically provision a default workspace for the initial administrator with serialized cold-boot locking."
        ),
    },
    "0.16.4": {
        "title": "Zero-Cost Vercel Cloud Deployment ($0/mo) with Neon Postgres & Smart Mac Agent Eco-Sleep",
        "excerpt": "Added instant serverless cold-boot support on Vercel with automatic Neon Postgres discovery, zero-Redis cloud operation, and smart idle eco-sleep in MarkovAgent.app so cloud databases scale to zero when idle.",
        "body_md": (
            "## What's new in v0.16.4\n\n"
            "- **Resilient Vercel Cloud serverless startup** — the cloud backend now boots in milliseconds, automatically connects to Neon Postgres (including vector search for the knowledge base), and operates cleanly without requiring a separate paid cache service.\n"
            "- **Smart cloud eco-sleep in `MarkovAgent.app`** — when no test runs are queued, the macOS client smoothly slows its cloud check-ins to once every `5.5 minutes` (while remaining *Online*), allowing the cloud database to automatically sleep at zero cost (`$0/mo`) during idle hours."
        ),
    },
    "0.16.3": {
        "title": "Behind-Window Liquid Glass Translucency & 1:1 Figma-to-SwiftUI Visual Parity in MarkovAgent.app",
        "excerpt": "Enabled live behind-window macOS 27.3 wallpaper translucency across the floating sidebar, frosted window canvas, and menu bar popover, and aligned every SwiftUI tab 1:1 with the Figma design system.",
        "body_md": (
            "## What's new in v0.16.3\n\n"
            "- **Genuine behind-window Liquid Glass translucency (`NSVisualEffectView .behindWindow`)** — removed the opaque backdrop gradient so the user's macOS 27.3 desktop wallpaper softly refracts through the floating `r=14` sidebar, frosted content layer, and menu bar popover (while automatically honoring *Reduce Transparency*).\n"
            "- **1:1 Figma-to-SwiftUI visual & structural parity** — unified the `960×656` frameless window shell (placing native traffic lights inside the floating left sidebar aligned with the top-right status capsule) and rebuilt all 4 tabs (*Connection*, *Mode & Models*, *Simulators & Emulators*, *Event Log*) plus the menu bar popover to match the Figma screens 1:1."
        ),
    },
    "0.16.2": {
        "title": "Apple HIG macOS 27.3 Liquid Glass Design System (Dark, Light & Reduced Transparency) across Figma and MarkovAgent.app",
        "excerpt": "Upgraded both the Figma design system and native SwiftUI MarkovAgent.app client to Apple HIG macOS 27.3 Liquid Glass and WCAG 2.2 AA / APCA standards with adaptive Light/Dark palettes, concentric squircles, SMAppService login items, 16 GB OOM guardrails, and simulator/log filtering.",
        "body_md": (
            "## What's new in v0.16.2\n\n"
            "- **Apple HIG macOS 27.3 Liquid Glass optical architecture** — separated the translucent *Functional Liquid Glass Layer* (floating sidebar `r=14`, toolbar capsules, and `MenuBarExtra` popover `r=24`) from the high-contrast *Vibrant Content Layer*, using concentric G2 squircles and monochrome/accented SF Symbols 7.\n"
            "- **Adaptive Light / Dark appearances & WCAG 2.2 AA / APCA accessibility** — `MarkovAgent.app` dynamically adapts to macOS Light and Dark modes, honors *Reduce Transparency* and *Reduce Motion*, and adds full keyboard navigation (`⌘0`, `⌘1–⌘4`, `⌘R`, `⌘,`) and VoiceOver traits.\n"
            "- **First-run onboarding, SSD storage controls & 16 GB OOM guardrail** — added pre-flight environment checks on first launch, confirmation-gated Keychain unpairing, `SMAppService` launch-at-login toggle, SSD free-space gauge, Finder/model cleanup controls, and a 16 GB unified-memory guardrail.\n"
            "- **Simulator search, ScreenCaptureKit status & diagnostic log export** — added instant iOS/Android device filtering, macOS Screen Recording permission guidance, and 1-click `.log` diagnostic bundle export."
        ),
    },
    "0.16.1": {
        "title": "Western-only LLM stack alignment (Gemma 4, Ministral 3, Shieldstral, Granite 4.1, Nomic Embed v2) across macOS Agent and UI",
        "excerpt": "Aligned the macOS ModelPackManager, model registration templates, and built-in documentation exclusively with our approved 11-model Western AI stack.",
        "body_md": (
            "## What's new in v0.16.1\n\n"
            "- **100% Western model pack in `MarkovAgent.app` (`ModelPackManager`)** — the *Full AI · 13 Agents* tier now tracks and downloads our exact production Western model lineup: **Google Gemma 4 E4B/E2B**, **Mistral Ministral 3 8B/3B**, **Mistral Shieldstral 1.0 3B**, **IBM Granite 4.1 3B**, and **Nomic Embed Text v2 MoE** (alongside `OmniParser v2`, `SigLIP 2`, and `DeBERTa v3`). Existing local GGUF weights are detected automatically on first launch.\n"
            "- **Updated model templates & help articles** — refreshed model family defaults, HuggingFace browser family detection, and help documentation (`gemma-4 / ministral / granite / llama-3`)."
        ),
    },
    "0.16.0": {
        "title": "Native macOS 27.3 Liquid Glass client, 1-click cloud pairing, and tiered 16 GB Core-Only / 36+ GB Full AI profiles",
        "excerpt": "Connect any Apple Silicon Mac to cloud or on-prem Markov servers in one click via markov://, stream live simulator video through NAT, and run smoothly on 16 GB Macs in Core-Only mode or 36+ GB workstations in Full AI mode.",
        "body_md": (
            "## What's new in v0.16.0\n\n"
            "- **Native Markov Agent for macOS 27.3 (Liquid Glass)** — standalone desktop & menu-bar client built with macOS 27.3 Liquid Glass materials, live Xcode / iOS Simulator / Android Emulator health checks, and local AI runtime controls.\n"
            "- **1-click cloud connection (`markov://connect`)** — mint workspace-scoped runner tokens (`mkv_live_...`), pair your Mac directly from the web UI in a single click, and auto-seed available simulator devices on fresh cloud deployments.\n"
            "- **Tiered hardware profiles: 16 GB Core-Only & 36+ GB Full AI** — **16 GB** Macs run deterministic exploration and scripted flows effortlessly in *Core-Only* mode without loading local LLMs, **24 GB** Macs enable *Compact AI*, and **36+ GB** Macs unlock the complete multimodal *Full AI* pipeline.\n"
            "- **Outbound live simulator video streaming & serverless-safe builds** — remote Mac runners behind NAT pull `.app.zip`, `.ipa`, and `.apk` archives securely (with Vercel Blob & `/tmp` serverless fallback) and push live MJPEG simulator frames straight to your browser."
        ),
    },
    "0.15.3": {
        "title": "Unified Dictionaries section and cloud build configuration",
        "excerpt": "Removed the duplicate Custom Dictionaries sidebar item — all system and workspace dictionaries now live together inside the single Dictionaries hub.",
        "body_md": (
            "## What's new in v0.15.3\n\n"
            "- **Single unified Dictionaries hub** — workspace custom dictionaries and system dictionaries are consolidated under **Dictionaries** with *All / System / Custom* filtering and automatic redirects from legacy links.\n"
            "- **Cloud SPA routing and Python dependency metadata** — added `vercel.json` SPA rewrite rules and `pyproject.toml` runtime dependencies."
        ),
    },
    "0.15.2": {
        "title": "Plain human language across Run summaries, device names, and result tabs",
        "excerpt": "Technical SDK image strings and package identifiers are replaced with friendly app and device names, duplicate summary metadata is removed, and tabs use approachable everyday language.",
        "body_md": (
            "## What's new in v0.15.2\n\n"
            "- **Clean single-line run context without duplication** — app name, device & OS, mode, and run duration now sit in one clear header line instead of repeating across a separate metadata table.\n"
            "- **Human-readable device and application names** — raw emulator image IDs and package names (`pixel_10_pro`, `system-images;android-36...`, `com.android.settings`) automatically display as **Pixel 10 Pro, Android 16**, **Android Settings**, and **ShopDemo**, with technical IDs tucked into tooltips.\n"
            "- **Jargon-free tabs and mode descriptions** — technical terms have been replaced with clear product wording (*Screen Map*, *Screens & Steps*, *Download diagram*, *Hybrid*, *Fast traversal*)."
        ),
    },
    "0.15.1": {
        "title": "Pinned Actions column on compact Run views and clean dashboard popover tooltips",
        "excerpt": "The Actions column in Runs stays sticky-pinned on 768px split-screen displays, and widget toolbar tooltips auto-dismiss when opening export menus or delete confirmations.",
        "body_md": (
            "## What's new in v0.15.1\n\n"
            "- **Sticky Actions column in Runs on compact (`768px`) split-screen views** — the **Results** and delete controls remain pinned at the right edge without requiring horizontal scrolling.\n"
            "- **Clean tooltip dismissal on dashboard widgets** — button tooltips automatically hide as soon as the export menu or delete confirmation popover opens."
        ),
    },
    "0.15.0": {
        "title": "Command Palette (⌘K), defect triage lifecycle, complete RU/EN content localization, and WCAG 2.2 AA refinement",
        "excerpt": "Instant navigation and quick actions via ⌘K / Ctrl+K, configurable defect triage statuses with one-click screen jump, header & login RU/EN switcher, and full English localization across Help Center, Release Notes, Dashboards, and AI Assistant.",
        "body_md": (
            "## What's new in v0.15.0\n\n"
            "- **Global Command Palette (`⌘K` / `Ctrl+K`)** — jump to any section, recent run, or scenario, start a new exploration run, open the AI Assistant, or toggle theme and language directly from the keyboard.\n"
            "- **Defect triage lifecycle** — new configurable defect status dictionary (*Open*, *Confirmed*, *In progress*, *Resolved*, *False positive*, *Won't fix*), multi-faceted filtering in run results, and one-click navigation from a defect card to its screen.\n"
            "- **End-to-end `RU + EN` localization** — language switchers on the sign-in screen, top bar, and user profile, plus full English support across the Help Center, Release Notes, dashboard data sources, AI Assistant replies, and all 15 system dictionaries.\n"
            "- **Design system, graph & responsive polish** — enhanced WCAG 2.2 AA contrast tokens, persistent conversation history and Markdown rendering in the AI Assistant, responsive drawers, and pinned action columns on compact displays."
        ),
    },
    "0.14.3": {
        "title": "Preserved custom scenario layout positions and clean save state on navigation",
        "excerpt": "Compact Start and End nodes stay exactly where placed when opening a scenario, and the Save button remains disabled until you make an edit.",
        "body_md": (
            "## What's new in v0.14.3\n\n"
            "- **Exact node placement in the scenario flowchart** — automatic layout now runs only for unpositioned nodes with overlapping coordinates, preserving compact Start and End layouts arranged by the author.\n"
            "- **Clean save indicator when opening scenarios** — navigating from the scenario list into the visual editor keeps the **Save** button disabled and prevents false unsaved-changes prompts until an actual edit is made."
        ),
    },
    "0.14.2": {
        "title": "Zero horizontal scroll on compact displays, localized sidebar role badge, and flowchart polish",
        "excerpt": "The runs table fits comfortably on 960px–1280px screens without horizontal scrolling, sidebar user roles localize into English, and flowchart state comparison ignores visual metadata.",
        "body_md": (
            "## What's new in v0.14.2\n\n"
            "- **Scroll-free Runs table on compact laptops (`960px–1280px`)** — balanced column widths ensure both **Results** and delete actions remain visible without horizontal scrolling.\n"
            "- **Bilingual user role badge and graph node captions** — the role label in the sidebar footer (`Administrator`, `QA Engineer`, `Viewer`) and state-graph node statuses switch languages in sync with the UI.\n"
            "- **Reliable change detection in the scenario editor** — transient diagram rendering fields are excluded from dirty-state checks so **Save** activates only after real user changes."
        ),
    },
    "0.14.1": {
        "title": "Compact Runs table layout, instant RU/EN language switching, and localized dictionaries",
        "excerpt": "Action buttons stay visible on 1280px displays, worker status and system dictionaries localize into English, and language selection saves immediately.",
        "body_md": (
            "## What's new in v0.14.1\n\n"
            "- **Compact Runs table on `1280×800` screens** — updated default visible column presets keep the **Actions** column permanently in view without horizontal scrolling.\n"
            "- **Localized worker indicator and system dictionaries** — header agent connection status (`Connected` / `Offline`), exploration modes, and run statuses translate automatically when switching languages.\n"
            "- **Instant language persistence in Settings** — selecting Russian or English immediately saves to your profile with feedback in the chosen language."
        ),
    },
    "0.14.0": {
        "title": "Refined Dark Mode, WCAG 2.2 AA accessibility, full RU/EN bilingual UI, and faster page loads",
        "excerpt": "Four-tier dark theme with high-contrast accessibility, full Russian and English support across all 37 screens, instant server-side run search, tabbed run results, and faster bundle loading.",
        "body_md": (
            "## What's new in v0.14.0\n\n"
            "### 🎨 Refined Dark Mode & WCAG 2.2 AA Accessibility\n\n"
            "- **High-contrast palette & four-tier Dark Mode** — crisp interactive accents meeting WCAG 2.2 AA contrast (`≥ 5.1:1`) paired with a clear four-elevation dark surface hierarchy across canvas, cards, drawers, and popovers.\n"
            "- **Unified page headers, empty states, and adaptive sidebar** — consistent layout across every section, automatic sidebar collapse on narrow screens (`< 1024px`), and a comfortably sized AI Assistant drawer.\n"
            "- **Full keyboard navigation & reduced motion** — semantic interactive controls with visible focus rings, screen-reader labels on icon buttons, a skip-to-content shortcut, and OS reduced-motion support.\n\n"
            "### 🌐 Bilingual Interface (`RU + EN`) & Shareable Deep Links\n\n"
            "- **Russian and English across all 37 pages** — switching languages in **Settings** immediately updates navigation, tables, dialogs, tooltips, and page metadata.\n"
            "- **URL-synced filters and tabs** — refreshing the page or using browser Back/Forward preserves active tabs, search queries, status filters, and editor modes.\n\n"
            "### ⚡ Faster Run Discovery, Tabbed Results & User Administration\n\n"
            "- **Instant search and quick status filters on Runs** — search by run title or `bundle_id` and filter by lifecycle status in one click.\n"
            "- **Structured run results tabs** — organized into **Overview**, **State Graph**, **Defects**, and **Screens & Transitions**, with accurate warning badges for cancelled runs and snapshot cleanup in the launch dialog.\n"
            "- **User editing & Knowledge Base reader** — edit user roles, status, and passwords from a dedicated drawer, and preview indexed Knowledge Base documents with human-readable match scores.\n"
            "- **Faster initial load** — heavy charting, graph visualization, and code editor engines now load on demand."
        ),
    },
    "0.13.1": {
        "title": "Compact exploration mode tags in the Runs list",
        "excerpt": "Concise mode badges from the system dictionary (AI Only, Hybrid, Monte Carlo) with full details shown on hover.",
        "body_md": (
            "## What's new in v0.13.1\n\n"
            "- **Cleaner mode badges in Runs** — the **Mode** column now displays concise labels (`AI Only`, `Hybrid`, `Monte Carlo`) while keeping the detailed technical explanation in a hover tooltip."
        ),
    },
    "0.13.0": {
        "title": "Split-screen responsiveness, unified dictionary labels, and stricter transaction verification",
        "excerpt": "Responsive layouts for narrow windows (768px–1280px), consistent mode labels across dashboards and runs, and accurate verification of financial transfer steps.",
        "body_md": (
            "## What's new in v0.13.0\n\n"
            "### 📱 Split-Screen & Narrow Window Responsiveness (`768px–1280px`)\n\n"
            "- **Sticky top bar & adaptive dictionary switcher** — the top header stays pinned while scrolling, and dictionary navigation automatically stacks above tables on narrower viewports.\n"
            "- **Aligned Theme Editor grid** — color pickers and numeric controls align cleanly along a single baseline across two- and three-column sections.\n"
            "- **Readable tables at every resolution** — prevented description clipping in dictionaries and removed unnecessary horizontal scrollbars in App Moderation and Support Tickets.\n\n"
            "### 📚 Single Source of Truth for Dictionary Labels & Versioning\n\n"
            "- **Unified exploration mode names** — runs, live progress, results, and dashboard widgets pull mode labels directly from the system dictionary.\n"
            "- **Synchronized release versioning** — sidebar version badge, OpenAPI docs, worker runtime, and What's New stay automatically aligned.\n\n"
            "### 🎯 Accurate Financial Operation Verification\n\n"
            "- **Form entry vs. completed transfer distinction** — the step verifier distinguishes opening a transfer form from confirming the transaction and updating account balances.\n"
            "- **Context-aware source & destination account selection** — the planner distinguishes pre-filled source accounts from empty recipient slots and safely dismisses the on-screen keyboard before coordinate taps."
        ),
    },
    "0.12.2": {
        "title": "SDUI list item disambiguation and dead-end branch protection",
        "excerpt": "Unique addressing for repeated list cells on iOS and Android, filtering of full-screen layout wrappers, and memory of dead-end navigation branches.",
        "body_md": (
            "## What's new in v0.12.2\n\n"
            "- **Disambiguation of repeated list cells** — list rows sharing generic template identifiers receive unique text and vertical-position qualifiers for accurate tap targeting.\n"
            "- **Full-screen container filtering** — non-interactive layout wrappers (`Group`, `ScrollArea`) are excluded from tap candidates so the planner interacts only with real controls.\n"
            "- **Dead-end memory & currency formatting** — backing out of an irrelevant screen deprioritizes the button that led there within the active sub-goal, and amount comparisons normalize spaces and currency symbols (`1 000 ₽` ≡ `1000`)."
        ),
    },
    "0.12.1": {
        "title": "Seamless frontend updates, dark-themed Swagger API docs, and State Graph polish",
        "excerpt": "Graceful recovery during hot deployments, automatic dark mode synchronization in embedded OpenAPI docs, and improved graph minimap legibility.",
        "body_md": (
            "## What's new in v0.12.1\n\n"
            "- **Seamless hot-deploy reloads** — open browser tabs automatically recover when a new frontend build is deployed without crashing on stale assets.\n"
            "- **Light & Dark themes in Swagger UI (`Settings → API`)** — embedded API documentation automatically matches your active interface theme.\n"
            "- **State Graph & Screen Drawer polish** — improved minimap node proportions in both themes and widened the screen details drawer (`740px`)."
        ),
    },
    "0.12.0": {
        "title": "Ant Design 6 upgrade, unified system dictionaries, and goal nodes in Scenarios",
        "excerpt": "Modernized component library, 20+ configurable system and workspace dictionaries, natural-language Goal nodes with auto-layout, and separated bidirectional graph edges.",
        "body_md": (
            "## What's new in v0.12.0\n\n"
            "### ✨ Modernized UI & Ant Design 6\n\n"
            "- **Ant Design 6 migration** — refreshed tables, notifications, tabs, descriptions, and menus across the entire application.\n"
            "- **Laptop-friendly tables** — pinned action columns and separated Screens and Transitions tables on the run results page.\n"
            "- **Adaptive tag colors** — custom and preset dictionary badge colors automatically adjust contrast for both Light and Dark themes.\n\n"
            "### 📚 Centralized Dictionaries\n\n"
            "- **20+ configurable dictionaries** — run statuses, exploration modes, defect priorities/severities/kinds, action types, moderation statuses, LLM providers, and device profiles are centrally managed under **Dictionaries**.\n\n"
            "### 🧩 Visual Scenario Editor & State Graph\n\n"
            "- **AI Goal nodes & one-click auto-layout** — combine deterministic steps with natural-language goals and automatically arrange flowcharts.\n"
            "- **Curved bidirectional graph edges** — opposing transitions between two screens render as distinct arcs, and any discovered screen can launch a targeted follow-up run."
        ),
    },
    "0.11.0": {
        "title": "Hierarchical Sub-Goal Planner, Android (.apk) support, and 3,000-session scale",
        "excerpt": "Automatic decomposition of multi-stage business goals, full Android APK upload and live screen mirroring, and high-concurrency Redis Streams routing.",
        "body_md": (
            "## What's new in v0.11.0\n\n"
            "### 🧠 Hierarchical Sub-Goal Planner\n\n"
            "- **Conditional & multi-step objectives** — complex instructions (e.g., *\"if no secondary account exists, open one first, then transfer 1,000 RUB\"*) are automatically decomposed into verified sequential phases.\n"
            "- **Completion verification** — the agent validates the observed screen against expected outcomes before advancing and scrolls long views to locate off-screen targets.\n\n"
            "### 🤖 Android Parity & Enterprise Scale\n\n"
            "- **Android `.apk` support** — upload Android builds, execute full touch/text gestures, and stream live emulator video.\n"
            "- **High-concurrency architecture** — per-run event streams and worker slot pooling validated up to 3,000 concurrent sessions."
        ),
    },
    "0.10.0": {
        "title": "Authenticated Baseline Session Snapshots and Vault Entry Profiles",
        "excerpt": "Save signed-in simulator states, pick allowed Vault credentials at launch, and start runs directly from a pre-authenticated snapshot.",
        "body_md": (
            "## What's new in v0.10.0\n\n"
            "### 📸 Baseline Session Snapshots\n\n"
            "- **Save post-login state** — capture an authenticated simulator session including Keychain and app data container as a reusable baseline.\n"
            "- **Instant warm start** — launch new exploration runs directly from the PIN or home screen without reinstalling large application bundles.\n\n"
            "### 🔐 Scoped Test Data Selection\n\n"
            "- Choose exactly which **Test Data** entries (login, password, PIN, OTP) the agent is permitted to use during a specific run."
        ),
    },
    "0.9.0": {
        "title": "Unified State Graph, dynamic UI noise filtering, and Semantic Action Cache",
        "excerpt": "End-to-end graph recording across scenario warm-ups and free exploration, resilience against dynamic banners/timers, and faster repeat navigation.",
        "body_md": (
            "## What's new in v0.9.0\n\n"
            "- **Unified screen & transition graph** — scenario warm-up steps and subsequent autonomous exploration record into a single connected state graph.\n"
            "- **Dynamic SDUI noise filtering** — structural screen fingerprints ignore live balances, countdown timers, and promotional carousels to prevent duplicate graph nodes.\n"
            "- **Semantic action caching** — verified planner decisions are cached on familiar screens, significantly reducing step latency."
        ),
    },
    "0.8.0": {
        "title": "13-module multi-agent architecture and per-role LLM assignment matrix",
        "excerpt": "Specialized 13-role agent pipeline over Redis Streams with flexible mapping of local GGUF and remote API models.",
        "body_md": (
            "## What's new in v0.8.0\n\n"
            "- **13 specialized agent roles** — Planner, Grounder, Grounding Verifier, Screen Parser, Dynamic Perceiver, Context Identifier, Ambiguity Resolver, Reflection, Reward Critic, Safety Guard, Memory, Screen Seeker, and Platform Adapter.\n"
            "- **Module Assignments admin UI** — assign dedicated local or remote models and sampling profiles per role, and download GGUF weights directly from Hugging Face."
        ),
    },
    "0.7.0": {
        "title": "Live SimMirror video streaming and targeted runs from any graph screen",
        "excerpt": "Real-time WebSocket simulator video stream, shortest-path replay on the state graph, and launching exploration from any discovered node.",
        "body_md": (
            "## What's new in v0.7.0\n\n"
            "- **Live simulator video stream** — watch the device screen in real time alongside the live step timeline and lifecycle stage indicator.\n"
            "- **Run from this screen** — click any screen node on the state graph to compute the shortest replay path and start a new exploration run from that exact state."
        ),
    },
    "0.6.0": {
        "title": "Custom Dashboards, KPI Widgets, and Sandboxed Widget Packages",
        "excerpt": "Stat, Progress, and Sparkline KPI cards, stacked bar charts, CSV/JSON export, click drill-downs, live auto-refresh, and custom HTML+JS widget packages.",
        "body_md": (
            "## What's new in v0.6.0\n\n"
            "- **New KPI widget types** — **Stat** (headline metric with period-over-period trend), **Progress** (goal gauge/bar), and **Sparkline** (compact trend line).\n"
            "- **Sandboxed custom widgets** — upload custom HTML+JS visualizations rendered safely inside an isolated `sandbox=\"allow-scripts\"` iframe via `postMessage`.\n"
            "- **Multi-series datasources & quick options** — stacked bars for runs by status/mode and defects by priority, configurable live auto-refresh, drill-down links, and one-click CSV/JSON export."
        ),
    },
    "0.5.0": {
        "title": "User avatars, customizable sidebar navigation, and extended theme palette",
        "excerpt": "Upload profile avatars, toggle sidebar menu items per user, and customize sidebar/surface colors and global font size.",
        "body_md": (
            "## What's new in v0.5.0\n\n"
            "- **Profile avatars** — upload a personal avatar (PNG/JPG/WebP/GIF up to 2 MB) visible across workspaces.\n"
            "- **Customizable sidebar navigation** — hide unused sections from your personal sidebar while keeping direct URL access.\n"
            "- **Extended theme palette & font scaling** — customize accent, surface, and sidebar colors plus global font size (`12–18px`) synced across devices."
        ),
    },
    "0.4.0": {
        "title": "Enterprise Branding, Light/Dark Themes, and What's New Center",
        "excerpt": "White-label company branding, Light/Dark/System theme switcher, personal theme overrides, and in-app release notes.",
        "body_md": (
            "## What's new in v0.4.0\n\n"
            "- **System-wide branding** — configure product name, logos, favicon, and corporate color palette under **Settings → Branding**.\n"
            "- **Light, Dark & System themes** — switch themes from the top bar, plus save personal per-user color overrides under **Profile → My Theme**.\n"
            "- **What's New center** — unread release indicator in the sidebar with full release history."
        ),
    },
    "0.3.0": {
        "title": "Extension App Store, Jira & GenAI Integrations, and Help Portal",
        "excerpt": "Workspace extension catalog with moderation workflow, Jira defect export, GenAI RAG client, installation audit log, and Help Center.",
        "body_md": (
            "## What's new in v0.3.0\n\n"
            "- **Extension App Store** — browse featured and categorized extensions and install them per workspace with admin moderation.\n"
            "- **Jira & GenAI integrations** — push detected defects to Jira and query enterprise LLMs with RAG documents.\n"
            "- **Installation audit log & Help Center** — full history of workspace extension changes plus searchable documentation and support tickets."
        ),
    },
    "0.2.0": {
        "title": "System Dictionaries, Role-Based Access Control, and Multi-Tenant Workspaces",
        "excerpt": "Isolated team workspaces, customizable RBAC permission roles, and admin-curated system and custom dictionaries.",
        "body_md": (
            "## What's new in v0.2.0\n\n"
            "- **Workspaces** — multi-tenant isolation for runs, scenarios, dashboards, and test data.\n"
            "- **Granular RBAC** — built-in (`admin`, `tester`, `viewer`) and custom roles with per-section CRUD permissions.\n"
            "- **System & custom dictionaries** — centralized reference catalogs for platforms, OS versions, devices, actions, and workspace-specific lookup lists."
        ),
    },
    "0.1.0": {
        "title": "Automated Simulator & Emulator Lifecycle",
        "excerpt": "Managed iOS Simulator and Android Emulator provisioning, UI build uploads, and curated device catalog.",
        "body_md": (
            "## What's new in v0.1.0\n\n"
            "- **iOS Simulator & Android Emulator lifecycle** — automatic boot, app installation, launch, and teardown.\n"
            "- **Browser build uploads** — upload `.app.zip`, `.ipa`, and `.apk` packages with automatic `bundle_id` extraction.\n"
            "- **Device catalog administration** — control which device profiles and OS versions are available to QA teams."
        ),
    },
    "0.0.1": {
        "title": "Initial Markov Prototype",
        "excerpt": "First release featuring MCTS exploration, AI/MC/Hybrid modes, real-time state graph, natural-language scenarios, and RAG knowledge base.",
        "body_md": (
            "## What's new in v0.0.1\n\n"
            "- **Three exploration modes** — AI Only, Monte Carlo, and Hybrid.\n"
            "- **Real-time State Graph** — live visualization of discovered screens and UI transitions with screenshots.\n"
            "- **Scenarios & RAG Knowledge Base** — natural-language warm-up flows and PDF/DOCX/TXT specification documents for automated compliance checks."
        ),
    },
}


def localize_release_note_fields(
    version: str,
    title: str,
    excerpt: str | None,
    body_md: str,
    lang: str,
) -> tuple[str, str | None, str]:
    if lang != "en":
        return title, excerpt, body_md
    tr = RELEASE_NOTES_EN.get(version)
    if not tr:
        return title, excerpt, body_md
    new_title = tr["title"] if has_cyrillic(title) else title
    new_excerpt = (
        tr["excerpt"]
        if (excerpt is None or has_cyrillic(excerpt))
        else excerpt
    )
    new_body = tr["body_md"] if has_cyrillic(body_md) else body_md
    return new_title, new_excerpt, new_body


# ── Dashboards & Datasources ─────────────────────────────────────────────────

DASHBOARD_TITLES_EN: dict[str, str] = {
    "Основной дашборд": "Overview Dashboard",
    "Виджет": "Widget",
    "Запуски по статусам": "Runs by status",
    "Дефекты по приоритетам": "Defects by priority",
    "Дефекты по приоритету": "Defects by priority",
    "Запуски за последние 14 дней": "Runs (last 14 days)",
    "Последние запуски": "Recent runs",
    "Последние запуски (таблица)": "Recent runs",
    "Последние дефекты": "Recent defects",
    "Последние дефекты (таблица)": "Recent defects",
}

DATASOURCE_GROUPS_EN: dict[str, str] = {
    "runs": "Runs",
    "defects": "Defects",
    "screens": "Screens",
    "edges": "Transitions",
    "scenarios": "Scenarios",
    "test_data": "Test data",
    "apps": "Apps",
    "users": "Users",
    "feedback": "Feedback",
}

DATASOURCE_META_EN: dict[str, tuple[str, str]] = {
    "runs.by_status": (
        "Runs by status",
        "Number of runs grouped by current lifecycle status.",
    ),
    "runs.by_mode": (
        "Runs by exploration mode",
        "Run distribution across AI Only, Monte Carlo, and Hybrid modes.",
    ),
    "runs.by_platform": (
        "Runs by platform",
        "Run count split across iOS and Android.",
    ),
    "runs.by_device": (
        "Runs by device",
        "Top-N target devices with the most runs.",
    ),
    "runs.by_bundle": (
        "Runs by application",
        "Top-N bundle IDs tested most frequently.",
    ),
    "runs.by_day": (
        "Runs over the last N days",
        "Daily time series of launched exploration runs.",
    ),
    "runs.by_hour_of_day": (
        "Runs by hour of day",
        "Hourly distribution showing when tests are typically launched.",
    ),
    "runs.duration_by_day": (
        "Average run duration by day",
        "Daily average duration (in seconds) of completed runs.",
    ),
    "runs.duration_distribution": (
        "Run duration distribution",
        "Min, quartiles, median, and max duration of completed runs (boxplot).",
    ),
    "runs.success_rate_by_day": (
        "Run success rate by day",
        "Daily percentage of runs reaching Completed status.",
    ),
    "runs.avg_steps_by_day": (
        "Average steps per run by day",
        "Average number of agent transitions per run each day.",
    ),
    "runs.recent": (
        "Recent runs (table)",
        "Tabular list of recent runs with key execution metadata.",
    ),
    "runs.by_day_by_status": (
        "Runs by day × status (multi-series)",
        "Daily multi-series breakdown per run status — ideal for stacked bar charts.",
    ),
    "runs.by_day_by_mode": (
        "Runs by day × mode (multi-series)",
        "Daily multi-series breakdown per exploration mode.",
    ),
    "runs.total_last_n_days": (
        "Runs in last N days (KPI)",
        "Total runs over the last N days compared against the preceding N-day baseline.",
    ),
    "runs.success_rate_current": (
        "Run success rate (KPI)",
        "Percentage of completed runs over the last N days vs. preceding N-day baseline.",
    ),
    "defects.by_priority": (
        "Defects by priority",
        "Detected defects grouped by priority level (excluding false positives).",
    ),
    "defects.by_kind": (
        "Defects by kind",
        "Detected defects grouped by classification kind (crash, validation, UI, etc.).",
    ),
    "defects.by_day": (
        "Defects by day",
        "Daily time series of newly detected defects.",
    ),
    "defects.by_day_by_priority": (
        "Defects by day × priority (multi-series)",
        "Daily multi-series defect counts per priority — ideal for stacked bars.",
    ),
    "defects.active_count": (
        "Active defects (KPI)",
        "Open/confirmed/in-progress defects over the last N days vs. preceding N days (excludes resolved, won't-fix, and false-positive defects).",
    ),
    "defects.top_screens": (
        "Screens with most defects",
        "Top-N screens where the agent detected the highest number of defects.",
    ),
    "defects.recent": (
        "Recent defects (table)",
        "Tabular list of recently detected defects for quick review.",
    ),
    "screens.top_by_run": (
        "Runs with most discovered screens",
        "Top-N runs ranked by unique screen count.",
    ),
    "screens.top_by_visits": (
        "Most visited screens",
        "Top-N screens ranked by cumulative visit count.",
    ),
    "edges.by_action_type": (
        "Transitions by action type",
        "Distribution of taps, text inputs, swipes, and scrolls performed by the agent.",
    ),
    "edges.success_ratio": (
        "Transition success ratio",
        "Comparison of succeeded vs. failed UI transitions.",
    ),
    "scenarios.by_active": (
        "Scenarios: active vs. disabled",
        "Count of active and disabled scenarios in the workspace.",
    ),
    "scenarios.recent": (
        "Recent scenarios (table)",
        "Recently updated scenarios in the workspace.",
    ),
    "test_data.by_category": (
        "Test data by category",
        "Number of test data entries in each category.",
    ),
    "apps.by_category": (
        "Store apps by category",
        "Distribution of approved App Store extensions by category.",
    ),
    "apps.installs_top": (
        "Most installed apps",
        "Top-N extensions ranked by installations in this workspace.",
    ),
    "apps.installs_total": (
        "Total app installations (KPI)",
        "Total number of installed extensions in this workspace.",
    ),
    "users.by_role": (
        "Users by role",
        "Platform user distribution across RBAC roles.",
    ),
    "users.active_count": (
        "Active users (KPI)",
        "Total active users who are members of this workspace.",
    ),
    "feedback.by_status": (
        "Feedback tickets by status",
        "Support tickets grouped by New, In progress, and Closed.",
    ),
    "feedback.by_kind": (
        "Feedback tickets by type",
        "Support tickets grouped by Bug, Question, Proposal, and Other.",
    ),
}


def localize_dashboard_title(title: str | None, lang: str) -> str | None:
    if lang != "en" or not title:
        return title
    return DASHBOARD_TITLES_EN.get(title.strip(), title)


def localize_datasource_metadata_list(
    items: list[dict[str, Any]], lang: str
) -> list[dict[str, Any]]:
    if lang != "en":
        return items
    out: list[dict[str, Any]] = []
    for item in items:
        d = copy.deepcopy(item)
        tr = DATASOURCE_META_EN.get(str(d.get("code") or ""))
        if tr:
            d["name"], d["description"] = tr
        out.append(d)
    return out


def localize_datasource_groups_list(
    groups: list[dict[str, str]], lang: str
) -> list[dict[str, str]]:
    if lang != "en":
        return groups
    return [
        {
            "code": g["code"],
            "name": DATASOURCE_GROUPS_EN.get(g["code"], g["name"]),
        }
        for g in groups
    ]
