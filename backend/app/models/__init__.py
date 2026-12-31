"""Model registry — importing this package registers every table on Base.metadata."""
from app.models.enums import (
    AdminAlertType,
    AlertSeverity,
    AlertStatus,
    ApprovalAction,
    ApprovalLinkDecision,
    EmailStatus,
    NotificationType,
    AuditAction,
    FeatureValueType,
    JobStatus,
    MediaType,
    OperationType,
    PlatformRole,
    PostStatus,
    ReminderChannel,
    ReminderStage,
    SetupTokenPurpose,
    SocialPlatform,
    TemplateCategory,
    ThemePreference,
    WorkspaceRole,
    WorkspaceStatus,
)
from app.models.user import RefreshToken, StaffSecondStep, User
from app.models.workspace import Workspace, WorkspaceMember
from app.models.brand import Brand
from app.models.post import ApprovalLog, Post, PostMedia
from app.models.social_account import PostMetricSnapshot, PublishJob, SocialAccount
from app.models.operational import AuditEvent, CaptionTemplate, UsageLog
from app.models.platform import (
    AdminAlert, BackupRun, Feature, Plan, PlanFeature, PlatformSetting, UsageDaily,
    UserSetupToken, WorkspaceFeatureOverride,
)
from app.models.approval import (
    ApprovalCertificate, ApprovalLink, ApprovalReminder, BrandContact, EmailOutbox, Notification,
)
from app.models.invitation import InvitationOptOut, WorkspaceInvitation
from app.models.contact import ContactRequest
from app.models.ai import AIGeneration
from app.models.memory import ChangeRequestText, ClientRule

__all__ = [
    "ApprovalAction", "AuditAction", "JobStatus", "MediaType", "OperationType",
    "PostStatus", "SocialPlatform", "TemplateCategory", "ThemePreference", "WorkspaceRole",
    "User", "RefreshToken", "StaffSecondStep", "Workspace", "WorkspaceMember", "Brand",
    "Post", "PostMedia", "ApprovalLog", "SocialAccount", "PublishJob", "PostMetricSnapshot",
    "UsageLog", "CaptionTemplate", "AuditEvent",
    "AdminAlertType", "AlertSeverity", "AlertStatus", "FeatureValueType",
    "PlatformRole", "SetupTokenPurpose", "WorkspaceStatus",
    "Plan", "Feature", "PlanFeature", "WorkspaceFeatureOverride", "PlatformSetting",
    "UserSetupToken", "UsageDaily", "AdminAlert", "BackupRun",
    "ApprovalLinkDecision", "NotificationType", "ApprovalLink", "BrandContact", "Notification",
    "ApprovalReminder", "ApprovalCertificate", "ReminderStage", "ReminderChannel",
    "EmailOutbox", "EmailStatus", "WorkspaceInvitation", "InvitationOptOut", "ContactRequest",
    "AIGeneration", "ChangeRequestText", "ClientRule",
]
