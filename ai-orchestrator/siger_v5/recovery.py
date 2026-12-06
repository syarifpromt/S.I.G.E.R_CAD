"""Versioned recovery records; fail closed when native state cannot be identified."""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict


def plan_key(comp):
    return hashlib.sha256(json.dumps([u.source_node for u in comp.units], sort_keys=True).encode()).hexdigest()


def serialize_receipt(comp, rec):
    return copy.deepcopy({"version": 1, "component": comp.doc_name, "plan_key": plan_key(comp), "doc_name": rec.doc_name,
            "doc_handle": rec.doc_handle, "completed_node_ids": rec.completed_node_ids,
            "symbols": asdict(rec.symbols), "snapshot": rec.checkpoint_snapshot,
            "failed_unit": asdict(rec.failed_unit) if rec.failed_unit else None,
            "unit_baseline": rec.unit_baseline,
            "feature_volume_deltas": rec.feature_volume_deltas})


class RecoveryMixin:
    async def recovery_call(self, tool, args):
        if self.available_tools is not None and tool not in self.available_tools:
            raise ValueError(f"Pemulihan memerlukan tool {tool}.")
        async for kind, payload in self.call_mcp_step(tool, args):
            if kind == "done":
                text, failed, _ = payload
                if failed:
                    raise ValueError(text)
                return json.loads(text)
        raise ValueError(f"Tidak ada hasil {tool}.")

    async def snapshot_document(self, rec):
        if not rec.doc_handle:
            return None
        try:
            features = await self.recovery_call("feature_list", {"doc": rec.doc_handle, "includeSystem": False, "limit": 500})
            info = await self.recovery_call("model_info", {"doc": rec.doc_handle})
            if not isinstance(features.get("features"), list) or features.get("truncated") or info.get("openSketch"):
                return None
            if "volumeMm3" not in info:
                return None
            return {"features": features["features"], "geometry": {k: info.get(k) for k in
                    ("volumeMm3", "areaMm2", "centerOfMassMm", "box")}}
        except Exception:
            return None

    async def rollback_failed_unit(self, rec):
        """Only remove newly created features; never remove checkpoint features."""
        baseline = rec.unit_baseline
        if not baseline:
            return False
        try:
            # An unsuccessful sketch_start can still leave an editing sketch.
            info = await self.recovery_call("model_info", {"doc": rec.doc_handle})
            if info.get("openSketch"):
                await self.recovery_call("sketch_finish", {"doc": rec.doc_handle})
            current = await self.snapshot_document(rec)
            if current is None:
                return False
            before = {f["name"] for f in baseline["features"]}
            after = {f["name"] for f in current["features"]}
            if not before.issubset(after):
                return False
            additions = [f["name"] for f in reversed(current["features"]) if f["name"] not in before]
            for name in additions:
                # No cascading deletion: dependencies outside the failed unit must block recovery.
                await self.recovery_call("feature_delete", {"doc": rec.doc_handle, "features": [name],
                                         "deleteChildren": False, "deleteAbsorbed": True})
            await self.recovery_call("doc_rebuild", {"doc": rec.doc_handle, "force": True})
            restored = await self.snapshot_document(rec)
            if restored != baseline:
                return False
            if rec.failed_unit:
                node = rec.failed_unit.node_id
                rec.feature_volume_deltas.pop(node, None)
                rec.symbols.node_features.pop(node.casefold(), None)
                rec.symbols.node_bodies.pop(node.casefold(), None)
            rec.checkpoint_snapshot = restored
            return True
        except Exception:
            return False

    async def resume_receipt(self, comp, raw):
        from .executor import ComponentExecutionReceipt, FailedUnitDiagnostic, SymbolTable
        if not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("plan_key") != plan_key(comp):
            return None
        try:
            rec = ComponentExecutionReceipt(doc_name=raw["doc_name"], doc_handle=raw["doc_handle"],
                completed_node_ids=list(raw["completed_node_ids"]), symbols=SymbolTable(**raw["symbols"]),
                unit_baseline=raw.get("unit_baseline"), checkpoint_snapshot=raw.get("snapshot"),
                feature_volume_deltas=raw.get("feature_volume_deltas", {}))
            ids = [u.node_id for u in comp.units]
            if rec.completed_node_ids != ids[:len(rec.completed_node_ids)] or not rec.checkpoint_snapshot:
                return None
            if await self.snapshot_document(rec) != rec.checkpoint_snapshot:
                return None
            await self.recovery_call("doc_activate", {"doc": rec.doc_handle, "allowEdit": True})
            if raw.get("failed_unit"):
                rec.failed_unit = FailedUnitDiagnostic(**raw["failed_unit"])
                if not await self.rollback_failed_unit(rec):
                    return None
            await self._sync_body_symbols(rec.doc_handle, rec.symbols)
            return rec
        except Exception:
            return None
