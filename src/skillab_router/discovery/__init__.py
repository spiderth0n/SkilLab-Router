"""SkilLab V2 Discovery Package infrastructure pipeline:
identify (study_tracker) -> absorb (proficiency) -> virtualize (vm_sizing) -> implement (handover).
"""

from .handover import (
    DEFAULT_PRICE_TABLE,
    ENTITLEMENT_ENV_VAR,
    PRICE_TABLE_STATUS,
    build_handover,
    quote_combination,
    sign_entitlement,
    verify_entitlement,
)
from .proficiency import CAPABILITY_DIMENSIONS, SPEC_STATUS, combination_hash, score_proficiency
from .study_tracker import (
    ALLOWED_PERIOD_DAYS,
    PRIVACY_NOTICE,
    VED_INTAKE_QUESTIONS,
    build_usage_profile,
    delete_study,
    intake_next_question,
    pause_study,
    record_event,
    record_intake_answer,
    resume_study,
    start_study,
    stop_study,
)
from .vm_sizing import size_vms

__all__ = [
    "ALLOWED_PERIOD_DAYS",
    "CAPABILITY_DIMENSIONS",
    "DEFAULT_PRICE_TABLE",
    "ENTITLEMENT_ENV_VAR",
    "PRICE_TABLE_STATUS",
    "PRIVACY_NOTICE",
    "SPEC_STATUS",
    "VED_INTAKE_QUESTIONS",
    "build_handover",
    "build_usage_profile",
    "combination_hash",
    "delete_study",
    "intake_next_question",
    "pause_study",
    "quote_combination",
    "record_event",
    "record_intake_answer",
    "resume_study",
    "score_proficiency",
    "sign_entitlement",
    "size_vms",
    "start_study",
    "stop_study",
    "verify_entitlement",
]
