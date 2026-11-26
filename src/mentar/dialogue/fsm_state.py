"""FSM state enum (extracted from dialogue/controller.py, card 406).

Standalone module so help_loop.py / probe_loop.py can import FSMState
without triggering a circular import through controller.py.
"""

from __future__ import annotations

from enum import Enum


class FSMState(str, Enum):
    SESSION_START         = "SESSION_START"
    NODE_SELECT           = "NODE_SELECT"
    PATTERN_SELECT        = "PATTERN_SELECT"
    PRESENT               = "PRESENT"
    AWAIT_ANSWER          = "AWAIT_ANSWER"
    SCORE                 = "SCORE"
    BKT_UPDATE            = "BKT_UPDATE"
    BRANCH_DECISION       = "BRANCH_DECISION"
    HELP_MODALITY_SELECT  = "HELP_MODALITY_SELECT"
    HELP_EXPLAIN          = "HELP_EXPLAIN"
    HELP_ELABORATE        = "HELP_ELABORATE"
    HELP_RECHECK_PRESENT  = "HELP_RECHECK_PRESENT"
    HELP_RECHECK_AWAIT    = "HELP_RECHECK_AWAIT"
    HELP_RECHECK_SCORE    = "HELP_RECHECK_SCORE"
    HELP_RECHECK_BKT_UPDATE = "HELP_RECHECK_BKT_UPDATE"
    HELP_RETRY_DECISION   = "HELP_RETRY_DECISION"
    LINK_BACK             = "LINK_BACK"
    PROBE_PRESENT         = "PROBE_PRESENT"
    PROBE_AWAIT_ANSWER    = "PROBE_AWAIT_ANSWER"
    PROBE_SCORE           = "PROBE_SCORE"
    PROBE_CLASSIFY        = "PROBE_CLASSIFY"
    ESCALATION_FREEZE     = "ESCALATION_FREEZE"
    SESSION_END_COMPLETE  = "SESSION_END_COMPLETE"
    SESSION_END_BY_LEARNER = "SESSION_END_BY_LEARNER"
    SESSION_END_BY_PARENT = "SESSION_END_BY_PARENT"
