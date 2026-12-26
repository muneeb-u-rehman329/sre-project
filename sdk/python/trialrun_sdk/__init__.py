"""TrialRun Python SDK: deterministic bucketing, local evaluation, event batching."""

__version__ = "2.4.0"

from .evaluate import BUCKETS, Evaluation, bucket, evaluate_flag  # noqa: E402
from .murmur3 import murmur3_32  # noqa: E402
from .signing import InvalidConfig, canonical_json, load_public_key, verify_envelope  # noqa: E402


def __getattr__(name):  # lazy import keeps `import trialrun_sdk` light for the server
    if name == "TrialRunClient":
        from .client import TrialRunClient
        return TrialRunClient
    raise AttributeError(name)


__all__ = ["BUCKETS", "Evaluation", "bucket", "evaluate_flag", "murmur3_32", "InvalidConfig",
           "canonical_json", "load_public_key", "verify_envelope", "TrialRunClient", "__version__"]
