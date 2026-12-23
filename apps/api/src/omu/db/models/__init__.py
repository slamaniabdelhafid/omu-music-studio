"""All ORM models. Importing this package registers every table on `Base.metadata`."""

from omu.db.models.billing import CreditLedgerEntry, StripeEvent, Subscription
from omu.db.models.edits import EditSnapshot, MixState, SongTrack
from omu.db.models.gpu import GpuPod, GpuSession, GpuVolume, SpendReconciliation
from omu.db.models.ideas import MelodyIdea, VoiceTake
from omu.db.models.music import (
    Asset,
    Candidate,
    Generation,
    Project,
    Song,
    SongMessage,
    SongVersion,
    StageOutput,
)
from omu.db.models.studio import StudioJob, StudioProject
from omu.db.models.tenancy import User, Workspace, WorkspaceMember
from omu.db.models.usage import LlmCall
from omu.db.models.voice import TrainingJob, VoiceProfile, voice_profile_clips

__all__ = [
    "Asset",
    "Candidate",
    "CreditLedgerEntry",
    "EditSnapshot",
    "Generation",
    "GpuPod",
    "GpuSession",
    "GpuVolume",
    "LlmCall",
    "MelodyIdea",
    "MixState",
    "Project",
    "Song",
    "SongMessage",
    "SongTrack",
    "SongVersion",
    "SpendReconciliation",
    "StageOutput",
    "StripeEvent",
    "StudioJob",
    "StudioProject",
    "Subscription",
    "TrainingJob",
    "User",
    "VoiceProfile",
    "VoiceTake",
    "Workspace",
    "WorkspaceMember",
    "voice_profile_clips",
]
