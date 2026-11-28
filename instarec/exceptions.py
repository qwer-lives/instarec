class RecordingError(Exception):
    """Base class for errors that prevent a recording from starting."""


class ManifestError(RecordingError):
    """Raised when the initial MPD manifest cannot be fetched or parsed."""


class InitSegmentError(RecordingError):
    """Raised when the initialization segments cannot be downloaded."""
