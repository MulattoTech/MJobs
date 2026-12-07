"""Provider-specific declarations for the shared ATS evidence detector."""

from services.ats_detection.providers.neogov import NEOGOV_ADAPTER, NeogovDetectionAdapter

__all__ = ["NEOGOV_ADAPTER", "NeogovDetectionAdapter"]
