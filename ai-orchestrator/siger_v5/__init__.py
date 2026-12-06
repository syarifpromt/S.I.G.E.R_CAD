"""S.I.G.E.R. CAD v5.0 — 1-Shot Parametric DSL Compiler & Deterministic B-Rep Pipeline.

Replaces multi-turn conversational tool-chatter with:
1. Single-call Parametric Program Synthesis (`SIGER-DSL` / `SigerProgram`)
2. Deterministic Python Geometry & Trigonometry Macro Expansion (`parametric_macros.py`)
3. Symbolic Entity Binding (`@node.body`, `@node.top_face`, `@node.circular_edges`) (`compiler.py`)
4. Zero-LLM Finishing, Real-Time Task Progress & Verified Native Autosave (`executor.py`)
5. Sub-millisecond `CADTest` B-Rep Predicate Verification + 1-Shot Locate-then-Infill Patching (`cadtest_verifier.py`, `surgical_patcher.py`)
"""
from __future__ import annotations

from .blueprint_reader import BLUEPRINT_LEDGER_TOOL_SPEC, validate_and_format_blueprint_ledger
from .cadtest_verifier import CadTestReport, verify_component_execution
from .compiler import (
    CompiledComponentPlan,
    CompiledExecutionPlan,
    CompiledFeatureUnit,
    compile_siger_program,
    validate_compiled_plan,
    validate_compiled_unit,
)
from .dsl_schema import (
    SIGER_DSL_PATCH_TOOL_SPEC,
    SIGER_DSL_TOOL_SPEC,
    SUPPORTED_OPERATIONS,
    validate_and_normalize_program,
)
from .executor import ComponentExecutionReceipt, ProgramExecutionReceipt, execute_compiled_program
from .pipeline import execute_v5_cad_turn, should_route_to_v5
from .visual_critic import (
    VISUAL_CRITIC_TOOL_SPEC,
    compose_multiview_contact_sheet,
    normalize_visual_audit,
    should_trigger_visual_refinement,
)

__all__ = [
    "SIGER_DSL_TOOL_SPEC",
    "SIGER_DSL_PATCH_TOOL_SPEC",
    "SUPPORTED_OPERATIONS",
    "validate_and_normalize_program",
    "CompiledFeatureUnit",
    "CompiledComponentPlan",
    "CompiledExecutionPlan",
    "compile_siger_program",
    "ComponentExecutionReceipt",
    "ProgramExecutionReceipt",
    "execute_compiled_program",
    "CadTestReport",
    "verify_component_execution",
    "should_route_to_v5",
    "execute_v5_cad_turn",
    "VISUAL_CRITIC_TOOL_SPEC",
    "compose_multiview_contact_sheet",
    "normalize_visual_audit",
    "should_trigger_visual_refinement",
]
