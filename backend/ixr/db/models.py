"""All tables (spec 5.3). Tables whose class has `__config__ = True` are the ones versioned and rolled back (★)."""
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    event,
    text,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from ixr.db.types import UtcDateTime, utcnow

NOCASE = String(collation="NOCASE")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s", "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s", "fk": "fk_%(table_name)s_%(column_0_N_name)s",
        "pk": "pk_%(table_name)s",
    })
    type_annotation_map = {datetime: UtcDateTime, dict[str, Any]: JSON, list[str]: JSON, int: BigInteger}
    __config__ = False


class IdMixin:
    # AUTOINCREMENT: numbers of deleted rows are never reused, so tags and history stay unambiguous.
    __table_args__: Any = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer,
                                    primary_key=True, autoincrement=True)


def args(*items):
    return (*items, {"sqlite_autoincrement": True})


def one_of(column: str, *values: str) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def alive(name: str, *cols: str) -> Index:
    """Unique among rows that are not soft-deleted."""
    return Index(name, *cols, unique=True, sqlite_where=text("deleted_at IS NULL"))


class Stamped:
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


# ---------- people ----------
class Admin(IdMixin, Stamped, Base):
    __tablename__ = "admins"
    username: Mapped[str] = mapped_column(NOCASE, unique=True)
    password_hash: Mapped[str]
    password_version: Mapped[int] = mapped_column(default=1)
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_enabled: Mapped[bool] = mapped_column(default=False)
    totp_last_step: Mapped[int | None]


class AdminRecoveryCode(IdMixin, Base):
    __tablename__ = "admin_recovery_codes"
    admin_id: Mapped[int] = mapped_column(ForeignKey("admins.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str]
    used_at: Mapped[datetime | None]


class User(IdMixin, Stamped, Base):
    __tablename__ = "users"
    __table_args__ = args(
        alive("uq_users_username_alive", "username"),
        CheckConstraint(one_of("kind", "normal", "system"), "kind"),
        CheckConstraint(one_of("status", "active", "disabled", "expired", "quota_exhausted"), "status"),
        CheckConstraint(one_of("reset_mode", "none", "monthly_day", "monthly_created", "weekly", "every_n_days"),
                        "reset_mode"),
        CheckConstraint("quota_bytes IS NULL OR quota_bytes > 0", "quota"),
        CheckConstraint("period_up >= 0 AND period_down >= 0 AND total_up >= 0 AND total_down >= 0", "usage"),
        CheckConstraint("length(sub_token) = 64", "token"),
    )
    username: Mapped[str] = mapped_column(NOCASE)
    display_name: Mapped[str]
    password_hash: Mapped[str | None]  # empty: cannot sign in to the portal
    password_version: Mapped[int] = mapped_column(default=1)
    kind: Mapped[str] = mapped_column(default="normal")
    enabled: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(default="active")  # result of the last evaluation (F-62)
    quota_bytes: Mapped[int | None]
    expires_at: Mapped[datetime | None]
    reset_mode: Mapped[str] = mapped_column(default="none")
    reset_value: Mapped[int | None]  # day of month / weekday / number of days
    next_reset_at: Mapped[datetime | None] = mapped_column(index=True)
    period_up: Mapped[int] = mapped_column(default=0)
    period_down: Mapped[int] = mapped_column(default=0)
    total_up: Mapped[int] = mapped_column(default=0)
    total_down: Mapped[int] = mapped_column(default=0)
    sub_token: Mapped[str] = mapped_column(unique=True)
    last_login_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]


# ---------- configuration (★) ----------
class Node(IdMixin, Stamped, Base):
    __tablename__ = "nodes"
    __config__ = True
    __table_args__ = args(
        alive("uq_nodes_name_alive", "name"), alive("uq_nodes_probe_port_alive", "probe_port"),
        CheckConstraint("port BETWEEN 1 AND 65535", "port"),
        CheckConstraint("probe_port IS NULL OR probe_port BETWEEN 1 AND 65535", "probe_port"),
    )
    name: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=True)
    protocol: Mapped[str] = mapped_column(default="vmess")
    address: Mapped[str]
    port: Mapped[int]
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)  # everything that depends on the protocol
    probe_port: Mapped[int | None]
    test_url: Mapped[str | None]  # opened through the node to see whether it works; empty: the one of the settings
    deleted_at: Mapped[datetime | None]


class Line(IdMixin, Stamped, Base):
    __tablename__ = "lines"
    __config__ = True
    __table_args__ = args(alive("uq_lines_node_id_alive", "node_id"))
    node_id: Mapped[int] = mapped_column(ForeignKey("nodes.id"))
    display_name: Mapped[str | None]  # empty: use the node's name
    enabled: Mapped[bool] = mapped_column(default=True)
    sort_order: Mapped[int] = mapped_column(default=0)
    deleted_at: Mapped[datetime | None]


class Pool(IdMixin, Stamped, Base):
    __tablename__ = "pools"
    __config__ = True
    __table_args__ = args(
        Index("uq_pools_system", "is_system", unique=True, sqlite_where=text("is_system = 1")),
        CheckConstraint("(fallback_type = 'block' AND fallback_node_id IS NULL) OR "
                        "(fallback_type = 'node' AND fallback_node_id IS NOT NULL)", "fallback"),
    )
    name: Mapped[str] = mapped_column(unique=True)
    keyword: Mapped[str] = mapped_column(default="")
    fallback_type: Mapped[str] = mapped_column(default="block")
    fallback_node_id: Mapped[int | None] = mapped_column(ForeignKey("nodes.id"))
    is_system: Mapped[bool] = mapped_column(default=False)  # auto-fast: always every enabled node
    test_url: Mapped[str | None]  # also opened through each of its nodes, only to tell the administrator


class PoolMember(Base):
    __tablename__ = "pool_members"
    __config__ = True
    pool_id: Mapped[int] = mapped_column(ForeignKey("pools.id", ondelete="CASCADE"), primary_key=True)
    node_id: Mapped[int] = mapped_column(ForeignKey("nodes.id"), primary_key=True)


class OutletMixin:
    """Where matching traffic goes. Real foreign keys, so an outlet cannot point at nothing (F-35)."""
    outlet_type: Mapped[str]

    @declared_attr
    def outlet_node_id(cls) -> Mapped[int | None]:
        return mapped_column(ForeignKey("nodes.id"))

    @declared_attr
    def outlet_pool_id(cls) -> Mapped[int | None]:
        return mapped_column(ForeignKey("pools.id"))


def outlet_check(*types: str, ip: bool = False) -> CheckConstraint:
    values = {"node": "outlet_node_id", "pool": "outlet_pool_id", **({"local_ip": "outlet_ip"} if ip else {})}
    options = []
    for t in types:
        parts = [f"{col} IS {'NOT ' if values.get(t) == col else ''}NULL" for col in values.values()]
        options.append(f"(outlet_type = '{t}' AND {' AND '.join(parts)})")
    return CheckConstraint(" OR ".join(options), "outlet")


class Port(IdMixin, Stamped, OutletMixin, Base):
    __tablename__ = "ports"
    __config__ = True
    __table_args__ = args(
        alive("uq_ports_port_alive", "port"), CheckConstraint("port BETWEEN 1 AND 65535", "port"),
        outlet_check("node", "pool", "block"),
    )
    port: Mapped[int]
    alias: Mapped[str]
    sniffing: Mapped[bool] = mapped_column(default=True)
    sniff_route_only: Mapped[bool] = mapped_column(default=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    deleted_at: Mapped[datetime | None]


class Rule(IdMixin, Stamped, OutletMixin, Base):
    __tablename__ = "rules"
    __config__ = True
    __table_args__ = args(
        outlet_check("node", "pool", "local_ip", "block", ip=True),
        # An empty rule would match everything (B-21), so the database refuses it too.
        CheckConstraint("(match_all = 1 AND domains = '[]' AND ips = '[]') OR "
                        "(match_all = 0 AND (domains <> '[]' OR ips <> '[]'))", "condition"),
        Index("ix_rules_scope", "port_id", "sort_order"),
    )
    port_id: Mapped[int | None] = mapped_column(ForeignKey("ports.id"))  # empty: global rule
    sort_order: Mapped[int]
    name: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=True)
    match_all: Mapped[bool] = mapped_column(default=False)
    domains: Mapped[list[str]] = mapped_column(default=list)
    ips: Mapped[list[str]] = mapped_column(default=list)
    outlet_ip: Mapped[str | None]


class DnsServer(IdMixin, Stamped, OutletMixin, Base):
    __tablename__ = "dns_servers"
    __config__ = True
    __table_args__ = args(outlet_check("node", "pool"))
    sort_order: Mapped[int]
    address: Mapped[str]
    domains: Mapped[list[str]] = mapped_column(default=list)
    skip_fallback: Mapped[bool] = mapped_column(default=False)
    enabled: Mapped[bool] = mapped_column(default=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSON(none_as_null=False))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str]


# ---------- grants and traffic ----------
class Grant(IdMixin, Base):
    __tablename__ = "grants"
    __table_args__ = args(
        # Revoked grants may outlive their target; active ones must have exactly the one that fits their kind.
        CheckConstraint("(kind = 'port' AND line_id IS NULL AND (active = 0 OR port_id IS NOT NULL)) OR "
                        "(kind = 'line' AND port_id IS NULL AND (active = 0 OR line_id IS NOT NULL))", "target"),
        CheckConstraint("active = 1 OR revoked_at IS NOT NULL", "revoked"),
        CheckConstraint("base_up >= 0 AND base_down >= 0 AND total_up >= 0 AND total_down >= 0", "usage"),
        Index("uq_grants_user_port_active", "user_id", "port_id", unique=True,
              sqlite_where=text("active = 1 AND port_id IS NOT NULL")),
        Index("uq_grants_user_line_active", "user_id", "line_id", unique=True,
              sqlite_where=text("active = 1 AND line_id IS NOT NULL")),
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str]
    port_id: Mapped[int | None] = mapped_column(ForeignKey("ports.id"), index=True)
    line_id: Mapped[int | None] = mapped_column(ForeignKey("lines.id"), index=True)
    target_name: Mapped[str]
    uuid: Mapped[str] = mapped_column(unique=True)
    tag: Mapped[str | None] = mapped_column(unique=True)  # written right after insert, see below
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    revoked_at: Mapped[datetime | None]
    revoke_reason: Mapped[str | None]
    revoke_revision_id: Mapped[int | None] = mapped_column(ForeignKey("config_revisions.id", ondelete="SET NULL"))
    base_up: Mapped[int] = mapped_column(default=0)
    base_down: Mapped[int] = mapped_column(default=0)
    process_epoch: Mapped[int] = mapped_column(default=0)  # the Xray process the baseline belongs to; 0: not known
    total_up: Mapped[int] = mapped_column(default=0)
    total_down: Mapped[int] = mapped_column(default=0)
    quiet_rounds: Mapped[int] = mapped_column(default=0)  # after revoking: settle until 3 rounds without change (B-16)


def grant_tag(kind: str, user_id: int, target_id: int, grant_id: int) -> str:
    """The identifier Xray knows a grant by (spec 5.4)."""
    return f"u{user_id}.{ {'port': 'p', 'line': 'l'}[kind] }{target_id}.g{grant_id}@ixr.local"


@event.listens_for(Grant, "after_insert")
def _write_tag(_mapper, connection, grant):
    target = grant.port_id if grant.kind == "port" else grant.line_id
    if grant.tag is None and target is not None:
        tag = grant_tag(grant.kind, grant.user_id, target, grant.id)
        connection.execute(update(Grant.__table__).where(Grant.__table__.c.id == grant.id).values(tag=tag))
        from sqlalchemy.orm.attributes import set_committed_value
        set_committed_value(grant, "tag", tag)


class CounterPending(Base):
    """Traffic billed while the Xray process could not be identified, to be corrected later (F-92)."""
    __tablename__ = "counter_pending"
    grant_id: Mapped[int] = mapped_column(ForeignKey("grants.id", ondelete="CASCADE"), primary_key=True)
    process_epoch: Mapped[int]
    base_up: Mapped[int]
    base_down: Mapped[int]
    total_up: Mapped[int]
    total_down: Mapped[int]
    credited_up: Mapped[int]
    credited_down: Mapped[int]
    sampled_up: Mapped[int | None]
    sampled_down: Mapped[int | None]


class _Traffic:
    bucket: Mapped[datetime] = mapped_column(primary_key=True)  # start of the hour, or of the day in the system's time zone
    dimension: Mapped[str] = mapped_column(primary_key=True)  # user / grant / port / node
    object_id: Mapped[int] = mapped_column(primary_key=True)
    up: Mapped[int]
    down: Mapped[int]

    @declared_attr.directive
    def __table_args__(cls):
        return (CheckConstraint(one_of("dimension", "user", "grant", "port", "node"), "dimension"),
                Index(f"ix_{cls.__tablename__}_object", "dimension", "object_id", "bucket"),
                {"sqlite_with_rowid": False})


class TrafficHourly(_Traffic, Base):
    __tablename__ = "traffic_hourly"


class TrafficDaily(_Traffic, Base):
    __tablename__ = "traffic_daily"


class TrafficCounter(Base):
    """Totals of ports and nodes. Users and grants carry their own. Port 0 is the shared IX entry."""
    __tablename__ = "traffic_counters"
    __table_args__ = (CheckConstraint(one_of("dimension", "port", "node"), "dimension"), {"sqlite_with_rowid": False})
    dimension: Mapped[str] = mapped_column(primary_key=True)
    object_id: Mapped[int] = mapped_column(primary_key=True)
    base_up: Mapped[int]
    base_down: Mapped[int]
    process_epoch: Mapped[int]
    total_up: Mapped[int]
    total_down: Mapped[int]
    since: Mapped[datetime]


class NodeStatus(Base):
    __tablename__ = "node_status"
    __table_args__ = (CheckConstraint(one_of("state", "unknown", "ok", "watching", "offline"), "state"),)
    node_id: Mapped[int] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True)
    fingerprint: Mapped[str | None]  # of the node's settings when this was measured
    state: Mapped[str] = mapped_column(default="unknown")
    state_since: Mapped[datetime | None]
    latency_ms: Mapped[int | None]
    ok_count: Mapped[int] = mapped_column(default=0)
    fail_count: Mapped[int] = mapped_column(default=0)
    checked_at: Mapped[datetime | None]
    resolved_ip: Mapped[str | None]
    resolved_at: Mapped[datetime | None]
    exit_ip: Mapped[str | None]
    exit_ms: Mapped[int | None]  # from the request to the answer, through the node
    exit_checked_at: Mapped[datetime | None]


class NodeTest(IdMixin, Base):
    """What came of opening the test address through a node (N-04). For display and messages, never for routing."""
    __tablename__ = "node_tests"
    __table_args__ = args(Index("ix_node_tests_node", "node_id", "id"))
    node_id: Mapped[int] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    pool_id: Mapped[int | None]  # empty: the ordinary address. No foreign key: pools go and come back with versions
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    ok: Mapped[bool]
    ms: Mapped[int | None]
    problem: Mapped[str | None]
    doubtful: Mapped[bool] = mapped_column(default=False)  # everything failed at once: probably not the node's fault


# ---------- messages ----------
class StoredSecret(Base):
    """Secrets that must be readable again, encrypted with the master key."""
    __tablename__ = "stored_secrets"
    name: Mapped[str] = mapped_column(primary_key=True)
    sealed: Mapped[bytes] = mapped_column(LargeBinary)
    hint: Mapped[str]  # the last few characters
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Alert(Base):
    """What the administrator was told or is to be told: see notify.py."""
    __tablename__ = "alerts"
    key: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    mark: Mapped[str]
    text: Mapped[str]
    back: Mapped[str | None]
    due: Mapped[bool]
    told: Mapped[bool]
    sent_at: Mapped[datetime | None]
    seen_at: Mapped[datetime]


# ---------- applying, sessions, history ----------
class ConfigRevision(IdMixin, Base):
    __tablename__ = "config_revisions"
    __table_args__ = args(CheckConstraint(one_of("state", "pending", "applied", "rolled_back"), "state"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    actor: Mapped[str]
    summary: Mapped[str]
    snapshot: Mapped[dict[str, Any]]
    state: Mapped[str] = mapped_column(default="pending")
    applied_at: Mapped[datetime | None]


class Job(IdMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = args(
        CheckConstraint(one_of("queue", "config", "probe"), "queue"),
        CheckConstraint(one_of("state", "queued", "running", "succeeded", "failed", "interrupted"), "state"),
        # Identical waiting jobs are merged (F-104).
        Index("uq_jobs_queued_key", "queue", "dedupe_key", unique=True,
              sqlite_where=text("state = 'queued' AND dedupe_key IS NOT NULL")),
    )
    queue: Mapped[str]
    kind: Mapped[str]
    dedupe_key: Mapped[str | None]
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    state: Mapped[str] = mapped_column(default="queued", index=True)
    stage: Mapped[str] = mapped_column(default="queued")  # F-105
    message: Mapped[str | None]
    actor: Mapped[str]
    revision_id: Mapped[int | None] = mapped_column(ForeignKey("config_revisions.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class LoginSession(IdMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = args(CheckConstraint("(admin_id IS NULL) <> (user_id IS NULL)", "owner"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    password_version: Mapped[int]
    csrf_token: Mapped[str]
    ip: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(index=True)


class AuditLog(IdMixin, Base):
    __tablename__ = "audit_logs"
    __table_args__ = args(CheckConstraint(one_of("actor_type", "admin", "user", "system", "anonymous"), "actor_type"))
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor_type: Mapped[str]
    actor: Mapped[str]
    ip: Mapped[str | None]
    action: Mapped[str] = mapped_column(index=True)
    target_type: Mapped[str | None]
    target_id: Mapped[int | None]
    target_name: Mapped[str | None]
    success: Mapped[bool] = mapped_column(default=True)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Backup(IdMixin, Base):
    __tablename__ = "backups"
    filename: Mapped[str] = mapped_column(unique=True)
    size: Mapped[int]
    sha256: Mapped[str]
    automatic: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class BackupKey(IdMixin, Base):
    """At most one row. The panel can write backups with it, but not open them: see backup.py."""
    __tablename__ = "backup_keys"
    public_key: Mapped[str]
    private_key: Mapped[dict[str, Any]]  # encrypted with the backup password
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Tutorial(IdMixin, Stamped, Base):
    __tablename__ = "tutorials"
    title: Mapped[str]
    platform: Mapped[str]
    body: Mapped[str]  # Markdown; images are referenced as image:<name>
    downloads: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)  # [{label, url}]
    sort_order: Mapped[int] = mapped_column(default=0)
    enabled: Mapped[bool] = mapped_column(default=True)


class TutorialImage(IdMixin, Base):
    __tablename__ = "tutorial_images"
    __table_args__ = args(CheckConstraint("length(data) <= 1048576", "size"),
                          Index("uq_tutorial_images_name", "tutorial_id", "name", unique=True))
    tutorial_id: Mapped[int] = mapped_column(ForeignKey("tutorials.id", ondelete="CASCADE"))
    name: Mapped[str]
    mime: Mapped[str]
    data: Mapped[bytes] = mapped_column(LargeBinary)


CONFIG_MODELS = [m.class_ for m in Base.registry.mappers if m.class_.__config__]
