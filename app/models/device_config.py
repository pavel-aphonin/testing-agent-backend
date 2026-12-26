"""Persistent dictionary device & emulator targets for exploration runs.

Supports 4 managed categories in the Emulators & Devices dictionary:
1. Cloud emulators   (device_kind="emulator", scope="cloud")  — shared across workspace
2. Local emulators   (device_kind="emulator", scope="local")  — visible only to owner_user_id
3. Cloud physical    (device_kind="physical", scope="cloud")  — shared across workspace
4. Local physical    (device_kind="physical", scope="local")  — visible only to owner_user_id
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DeviceConfig(Base):
    """A concrete persistent emulator/simulator or physical device target."""

    __tablename__ = "device_configs"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )

    # Human-readable target name in the dictionary, e.g. "iPhone 17 Pro — Стенд QA"
    name: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )

    # "emulator" (iOS Simulator / Android AVD) or "physical" (USB / Wi-Fi hardware)
    device_kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="emulator", server_default="emulator"
    )

    # "cloud" (shared across workspace) or "local" (strictly private to owner_user_id)
    scope: Mapped[str] = mapped_column(
        String(20), nullable=False, default="cloud", server_default="cloud"
    )

    workspace_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    owner_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    runner_node_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("runner_nodes.id", ondelete="SET NULL"),
        nullable=True,
    )

    # "ios" or "android"
    platform: Mapped[str] = mapped_column(String(20), nullable=False)

    # Human-readable device model: "iPhone 17 Pro Max" / "Pixel 9 Pro"
    device_type: Mapped[str] = mapped_column(String(200), nullable=False)

    # Machine identifier used by xcrun/avdmanager or hardware model identifier:
    # iOS:     "com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro-Max"
    # Android: "pixel_9_pro_xl"
    device_identifier: Mapped[str] = mapped_column(String(300), nullable=False)

    # Human-readable OS version: "iOS 27.2" / "Android 16"
    os_version: Mapped[str] = mapped_column(String(50), nullable=False)

    # Machine identifier:
    # iOS:     "com.apple.CoreSimulator.SimRuntime.iOS-27-2"
    # Android: "system-images;android-36;google_apis_playstore;arm64-v8a"
    os_identifier: Mapped[str] = mapped_column(String(300), nullable=False)

    # Concrete simulator UDID, Android AVD name, or physical USB/ADB serial
    target_udid: Mapped[str | None] = mapped_column(
        String(200), nullable=True, index=True
    )

    # "ready" | "provisioning" | "pending_delete" | "offline" | "error"
    provisioning_state: Mapped[str] = mapped_column(
        String(30), nullable=False, default="ready", server_default="ready"
    )

    # Live runtime status reported by worker ("Booted", "Shutdown", "Connected", error text)
    status_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # List of coexisting installed app builds on this emulator/device
    installed_apps_json: Mapped[list[dict] | None] = mapped_column(
        JSON, nullable=True, default=list
    )

    # Only active targets appear in the tester's "New Run" dropdown.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_by_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
