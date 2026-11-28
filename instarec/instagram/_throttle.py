import time

from .. import log


class ConnectionLogThrottler:
    """Keeps a flapping push connection from flooding the log: the first error, bursts at most hourly, else daily."""

    REPORT_INTERVAL = 86400.0
    RAPID_FAIL_THRESHOLD = 3
    RAPID_FAIL_WINDOW = 600.0
    RAPID_FAIL_COOLDOWN = 3600.0

    def __init__(self):
        self.disconnect_count = 0
        self.last_log_time = 0.0
        self.last_rapid_log_time = 0.0
        self.recent_disconnects: list[float] = []
        self.alert_active = True
        self.awaiting_success_log = False

    def record_disconnect(self, error: str, retry_seconds: int, alert: bool = False) -> None:
        now = time.time()
        self.disconnect_count += 1
        self.recent_disconnects = [t for t in self.recent_disconnects if now - t <= self.RAPID_FAIL_WINDOW]
        self.recent_disconnects.append(now)
        if alert:
            self.alert_active = True

        if len(self.recent_disconnects) >= self.RAPID_FAIL_THRESHOLD:
            if self.last_rapid_log_time and now - self.last_rapid_log_time < self.RAPID_FAIL_COOLDOWN:
                return
            log.WATCH.error(
                f"Push listener failed {len(self.recent_disconnects)} times within {int(self.RAPID_FAIL_WINDOW)}s "
                f"({self.disconnect_count} reconnects since the last report): {error}. Retrying in {retry_seconds}s."
            )
            self.recent_disconnects.clear()
            self.last_rapid_log_time = now
        elif self.last_log_time == 0.0:
            log.WATCH.error(f"Push listener error: {error}. Retrying in {retry_seconds}s.")
        elif now - self.last_log_time >= self.REPORT_INTERVAL:
            days = round((now - self.last_log_time) / 86400.0, 1)
            log.WATCH.error(
                f"Push listener error ({self.disconnect_count} reconnects in the last {days} days): {error}. "
                f"Retrying in {retry_seconds}s."
            )
        else:
            return

        self.last_log_time = now
        self.disconnect_count = 0
        self.alert_active = True

    def record_attempt(self) -> None:
        if self.alert_active:
            log.WATCH.info("Connecting to Instagram push notifications (FBNS)...")
            self.alert_active = False
            self.awaiting_success_log = True

    def record_success(self) -> None:
        if self.awaiting_success_log:
            log.WATCH.info("Registered for push notifications. Waiting for live broadcasts.")
            self.awaiting_success_log = False
        self.alert_active = False
