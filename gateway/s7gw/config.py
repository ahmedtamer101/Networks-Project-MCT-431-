"""Defaults from docs/messages.md section 7. Change them here (and record them with each run)."""
from dataclasses import dataclass


@dataclass
class Config:
    queue_capacity: int = 16         # Req. IV. Full-queue policy: BLOCK production (reject 'queue_full')
    ack_timeout_s: float = 1.0       # wait for an ack, per try
    max_retries: int = 3             # 3 more tries after the first send (4 sends), same id each time
    completion_slack_s: float = 5.0  # completion deadline = inspect_ms + this
    max_result_age_s: float = 10.0   # a result older than this is stale (raised if the deadline is longer)
    hb_timeout_s: float = 3.0        # no heartbeat for this long = device disconnected
    serial_baud: int = 115200
    serial_retry_s: float = 0.25     # try to reopen a lost USB serial port this often
    tcp_retry_s: float = 0.5         # wait between TCP reconnect attempts to B
