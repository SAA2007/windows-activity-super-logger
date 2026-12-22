"""Native Windows Service host (`SuperLoggerV11Svc`) wrapping SupervisorManager (LocalSystem)."""

from __future__ import annotations

import sys
from pathlib import Path

V11_DIR = Path(__file__).resolve().parent
if str(V11_DIR) not in sys.path:
    sys.path.insert(0, str(V11_DIR))

from supervisor import SupervisorManager

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil

    class SuperLoggerV11Service(win32serviceutil.ServiceFramework):
        _svc_name_ = "SuperLoggerV11Svc"
        _svc_display_name_ = "Super Logger v11 Supervisor Service"
        _svc_description_ = (
            "Boot-level watchdog, outbound WSS tunnel manager, Admin shell executor, "
            "and zero-brick OTA rollback daemon for Super Logger v11."
        )

        def __init__(self, args):
            super().__init__(args)
            self._stop_event = win32event.CreateEvent(None, 0, 0, None)
            self._manager = SupervisorManager()

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            self._manager.shutdown()
            win32event.SetEvent(self._stop_event)

        def SvcDoRun(self):
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (self._svc_name_, ""),
            )
            self._manager.run_forever()

    if __name__ == "__main__":
        win32serviceutil.HandleCommandLine(SuperLoggerV11Service)

except ImportError:
    if __name__ == "__main__":
        print("pywin32 service modules unavailable; running supervisor in foreground.")
        SupervisorManager().run_forever()
