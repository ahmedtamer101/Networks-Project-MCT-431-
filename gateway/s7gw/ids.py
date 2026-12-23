"""Unique ids that survive a gateway restart (Req. VII/VIII).
Station B remembers the last 32 ids it saw. If the gateway restarted and reused id 1, B would think
it is a duplicate and silently skip the work. So the counters are saved to disk and never go backwards."""
import json
import os


class IdAllocator:
    def __init__(self, path: str):
        self.path = path
        self.next_cmd = 1
        self.next_job_base = 0
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.next_cmd = d["next_cmd_id"]
            self.next_job_base = d["next_job_base"]

    def _save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"next_cmd_id": self.next_cmd, "next_job_base": self.next_job_base}, f)

    def cmd_id(self) -> int:
        n = self.next_cmd
        self.next_cmd += 1
        self._save()
        return n

    def job_base(self, target: int) -> int:
        """Reserve ids job_base+1 .. job_base+target for one batch."""
        base = self.next_job_base
        if base + target > 0xFFFFFFFF:
            raise RuntimeError("job id space used up")
        self.next_job_base = base + target
        self._save()
        return base
