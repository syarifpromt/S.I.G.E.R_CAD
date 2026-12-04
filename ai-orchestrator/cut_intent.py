"""Keep a requested through cut from becoming a half-depth cut at a mid-plane."""
import math


class MidPlaneCutIntent:
    def __init__(self):
        self.frame = None
        self.symmetric_planes = []
        self.bodies = None

    @staticmethod
    def plane(frame):
        if not isinstance(frame, dict):
            return None
        origin, normal = frame.get("originMm"), frame.get("normal")
        if not all(isinstance(vector, list) and len(vector) == 3 and all(type(v) in (int, float) and math.isfinite(v) for v in vector)
                   for vector in (origin, normal)):
            return None
        length = math.sqrt(sum(value*value for value in normal))
        if length < 1e-9:
            return None
        return (list(origin), [value/length for value in normal])

    def observe(self, name, args, payload):
        if name in {"doc_new", "doc_open", "doc_activate", "doc_close", "doc_undo", "feature_delete"}:
            self.__init__()
        if not isinstance(payload, dict):
            return
        if name == "sketch_start":
            self.frame = self.plane(payload.get("frame"))
        model = payload.get("model") if isinstance(payload.get("model"), dict) else payload if name == "model_info" else {}
        count = model.get("bodies", model.get("bodyCount"))
        if isinstance(count, list):
            self.bodies = len(count)
        elif type(count) is int:
            self.bodies = count
        if name == "feature_extrude" and not args.get("cut") and args.get("end") == "mid_plane" and self.frame and self.bodies == 1:
            self.symmetric_planes.append(self.frame)

    def prepare(self, args, through_requested):
        if not (through_requested and args.get("cut") is True and args.get("end") == "through_all"
                and self.frame and self.bodies == 1):
            return args, False
        origin, normal = self.frame
        for base_origin, base_normal in self.symmetric_planes:
            parallel = abs(sum(a*b for a,b in zip(normal,base_normal))) > 1-1e-7
            distance = abs(sum((a-b)*n for a,b,n in zip(origin,base_origin,base_normal)))
            if parallel and distance < 1e-5:
                return {**args, "end": "through_all_both"}, True
        return args, False
