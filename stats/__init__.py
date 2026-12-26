"""TrialRun statistics library.

Our own implementations of every test used in the product. NumPy is used for
arrays and random numbers only; SciPy appears only in the test-suite, as an
independent cross-check.
"""

from .engine import AnalysisConfig, ArmData, MetricAnalysis, analyze
from .multiple_testing import benjamini_hochberg, holm
from .srm import srm_check
from .ttest import Summary, TestResult, proportions_ztest, welch_ttest

__all__ = ["AnalysisConfig", "ArmData", "MetricAnalysis", "analyze", "holm",
           "benjamini_hochberg", "srm_check", "Summary", "TestResult", "proportions_ztest",
           "welch_ttest"]
