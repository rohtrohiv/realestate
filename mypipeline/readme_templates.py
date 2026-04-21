"""Job-type-specific README scaffolds for Research\\<slug>\\README.md.

Each template must contain all seven exact section headings so the reviewer
pipeline can parse them consistently:
    ## 1. Problem
    ## 2. Proposed approach
    ## 3. Alternative approaches considered
    ## 4. What Theresa needs to approve
    ## 5. Execution instructions
    ## 6. Verification plan
    ## 7. Rollback plan
"""
from __future__ import annotations


_FIX = """\
# {title}

**Slug:** `{slug}`
**Created:** {created}
**Job type:** FIX
**Status:** research

---

## 1. Problem

{problem}

## 2. Proposed approach

<!-- FIX guidance: identify the root cause before the fix. Cite the code path that's broken (file:line). State the minimal-risk change. -->

## 3. Alternative approaches considered

<!-- At least one alternative fix + reason rejected. -->

## 4. What Theresa needs to approve

<!-- Risk, blast radius, time estimate, who/what affected, reversibility. -->

## 5. Execution instructions

<!-- Step-by-step, file-level. Must be executable by a fresh Claude session without re-derivation. -->

## 6. Verification plan

<!-- How we confirm the bug is actually fixed — end-to-end steps. -->

## 7. Rollback plan

<!-- Exact revert commands. -->
"""

_OPTIMIZATION = """\
# {title}

**Slug:** `{slug}`
**Created:** {created}
**Job type:** OPTIMIZATION
**Status:** research

---

## 1. Problem

{problem}

## 2. Proposed approach

<!-- OPTIMIZATION guidance: state the baseline measurement, the target, and the mechanism (caching, index, batching, etc.). No optimisations without a baseline number. -->

## 3. Alternative approaches considered

<!-- At least two alternative mechanisms — cost/benefit, reason rejected. -->

## 4. What Theresa needs to approve

<!-- Risk, blast radius, time estimate, who/what affected, reversibility. -->

## 5. Execution instructions

<!-- Step-by-step, file-level. Must be executable by a fresh Claude session. -->

## 6. Verification plan

<!-- Measured before/after numbers. End-to-end timing steps. -->

## 7. Rollback plan

<!-- Exact revert commands; how to verify perf is back to baseline. -->
"""

_NEW_FEATURE = """\
# {title}

**Slug:** `{slug}`
**Created:** {created}
**Job type:** NEW FEATURE
**Status:** research

---

## 1. Problem

{problem}

## 2. Proposed approach

<!-- NEW FEATURE guidance: describe the architecture at a high level. Call out integration points with existing code (file paths). Note what's reused vs new. -->

## 3. Alternative approaches considered

<!-- At least one alternative design + reason rejected. -->

## 4. What Theresa needs to approve

<!-- Risk, blast radius, time estimate, who/what affected, reversibility. -->

## 5. Execution instructions

<!-- Step-by-step, file-level. Executable cold. -->

## 6. Verification plan

<!-- End-to-end test steps. -->

## 7. Rollback plan

<!-- Exact revert commands. -->
"""

_TEMPLATES = {"fix": _FIX, "optimization": _OPTIMIZATION, "new_feature": _NEW_FEATURE}


def render_readme(job_type: str, *, title: str, slug: str, created: str, problem: str) -> str:
    tpl = _TEMPLATES.get(job_type, _FIX)
    return tpl.format(title=title, slug=slug, created=created, problem=problem)


def job_type_blurb(job_type: str) -> str:
    return {
        "fix": "Focus on root cause and minimal-risk solution.",
        "optimization": "Focus on performance, caching, and scalability.",
        "new_feature": "Focus on architecture and integration with existing system.",
    }.get(job_type, "")
