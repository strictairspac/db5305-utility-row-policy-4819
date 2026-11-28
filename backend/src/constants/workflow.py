from enum import StrEnum


class Role(StrEnum):
    OPERATOR = 'operator'
    REVIEWER = 'reviewer'
    VIEWER = 'viewer'


class Status(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETE = 'complete'
    FAILED = 'failed'


class ShiftStatus(StrEnum):
    ACTIVE = 'active'
    SEALED = 'sealed'


class SealStatus(StrEnum):
    UNSEALED = '未封存'
    VERIFIED = '核对通过'
    MISMATCH = '核对不符'


class SealCode(StrEnum):
    UNSEALED = 'unsealed'
    VERIFIED = 'verified'
    MISMATCH = 'mismatch'
