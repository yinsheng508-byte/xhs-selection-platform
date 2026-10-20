"""Per-slot capture settings; physical resource journals keep their common lock root."""

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.proxy import AdbBackend
from xhs_platform.mobile.capture.runtime import ManagedCapture


class CaptureFactory:
    def __init__(
        self, config, device, *, backend_factory=AdbBackend, manager_factory=ManagedCapture
    ):
        self.config, self.device = config, device
        self.backend_factory, self.manager_factory = backend_factory, manager_factory
        self.evidence_root = config.evidence_root / device.namespace / "responses"

    def __call__(self, context, seconds):
        if context.device_id != self.device.device_id:
            raise CoreError("ATTRIBUTION_MISMATCH", "conflict")
        return self.manager_factory(
            self.backend_factory(self.config.adb_path, self.device.serial),
            interpreter=self.config.capture_python.absolute(),
            confdir=self.config.confdir,
            evidence_root=self.evidence_root,
            port=self.device.capture_port,
            seconds=seconds,
            # Shared physical-resource root is intentional: separate lock roots would
            # let an old single-device process control the same proxy concurrently.
            state_directory=self.config.state_directory,
        )
