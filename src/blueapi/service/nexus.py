from pathlib import Path

from bluesky_nexus.callbacks import BaseCallback
from event_model.documents import RunStart
from nexusformat.nexus import NXroot


class NexusWriter(BaseCallback):
    """Writes one NeXus file per run to the numtracker-allocated
    ``<data_session_directory>/<scan_file>.nxs``."""

    def run_start(self, document: RunStart) -> None:
        super().run_start(document)
        self._path = (
            Path(document["data_session_directory"])  # type: ignore[typeddict-item]
            / f"{document['scan_file']}.nxs"  # type: ignore[typeddict-item]
        )

    def process_nexus_structure(self, generated_structure: NXroot) -> None:
        generated_structure.save(self._path)
