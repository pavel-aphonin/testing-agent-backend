"""SQLAlchemy ORM models. Importing this module registers all tables on Base.metadata."""

from app.models.agent_settings import AgentSettings
from app.models.app_audit import AppInstallationAudit, AppInstallationAuditAction
from app.models.app_event import AppEventDelivery
from app.models.app_package import (
    AppInstallation,
    AppPackage,
    AppPackageVersion,
    AppReview,
)
from app.models.attribute import Attribute, AttributeValue
from app.models.baseline_snapshot import BaselineSnapshot
from app.models.branding import BRANDING_SINGLETON_ID, SystemBranding
from app.models.custom_dictionary import (
    CustomDictionary,
    CustomDictionaryItem,
    CustomDictionaryPermission,
)
from app.models.dashboard import (
    Dashboard,
    DashboardPermission,
    DashboardPermissionLevel,
    DashboardWidget,
    WidgetPackage,
    WidgetTemplate,
)
from app.models.defect import (
    DefectKind,
    DefectModel,
    DefectPriorityRef,
    DefectSeverityRef,
)
from app.models.device_config import DeviceConfig
from app.models.help import (
    FeedbackKind,
    FeedbackStatus,
    FeedbackTicket,
    HelpArticle,
    HelpArticleSection,
    HelpArticleView,
)
from app.models.grounder_model import GrounderModel
from app.models.knowledge import EMBEDDING_DIM, KnowledgeChunk, KnowledgeDocument
from app.models.llm_model import LLMModel
from app.models.module_assignment import (
    ALL_MODULE_ROLES,
    ModuleAssignment,
    ModuleRole,
)
from app.models.notification import Notification, WorkspaceInvitation
from app.models.notification_type import NotificationType, WorkspaceNotificationSetting
from app.models.release_note import ReleaseNote, ReleaseNoteDismissal
from app.models.reference import (
    RefActionType,
    RefAppCategory,
    RefAppStatus,
    RefDefectKind,
    RefDefectStatus,
    RefDeviceType,
    RefExplorationMode,
    RefLlmProvider,
    RefOsVersion,
    RefPlatform,
    RefRunStatus,
    RefTestDataType,
    WorkspaceActionSetting,
)
from app.models.user_table_pref import UserTablePref
from app.models.role import Role
from app.models.run import Edge, Run, RunMode, RunStatus, Screen
from app.models.runner_node import RunnerNode
from app.models.scenario import Scenario
from app.models.system_prompt import SystemPrompt
from app.models.test_data import TestData
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember, WsRole

__all__ = [
    "AgentSettings",
    "AppEventDelivery",
    "AppInstallation",
    "AppInstallationAudit",
    "AppInstallationAuditAction",
    "AppPackage",
    "AppPackageVersion",
    "AppReview",
    "Attribute",
    "AttributeValue",
    "BaselineSnapshot",
    "BRANDING_SINGLETON_ID",
    "SystemBranding",
    "CustomDictionary",
    "CustomDictionaryItem",
    "CustomDictionaryPermission",
    "DefectKind",
    "DefectModel",
    "DefectPriorityRef",
    "DefectSeverityRef",
    "DeviceConfig",
    "EMBEDDING_DIM",
    "Edge",
    "GrounderModel",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "LLMModel",
    "ALL_MODULE_ROLES",
    "ModuleAssignment",
    "ModuleRole",
    "Notification",
    "NotificationType",
    "RefActionType",
    "RefAppCategory",
    "RefAppStatus",
    "RefDefectKind",
    "RefDefectStatus",
    "RefDeviceType",
    "RefExplorationMode",
    "RefLlmProvider",
    "RefOsVersion",
    "RefPlatform",
    "RefRunStatus",
    "RefTestDataType",
    "Role",
    "WorkspaceNotificationSetting",
    "Run",
    "RunMode",
    "RunStatus",
    "RunnerNode",
    "Scenario",
    "Screen",
    "SystemPrompt",
    "TestData",
    "User",
    "Workspace",
    "WorkspaceInvitation",
    "WorkspaceMember",
    "WsRole",
]
