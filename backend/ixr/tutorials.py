"""/api/admin/tutorials: writing what users read on their page (F-72). Nothing here concerns Xray, so it takes effect at once."""
import base64
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ixr import audit, auth
from ixr.db.models import Tutorial, TutorialImage
from ixr.errors import ApiError
from ixr.manage import _get, _In, bad, visible_name
from ixr.routing import OrderIn

router = APIRouter(prefix="/api/admin", dependencies=[Depends(auth.admin_only)])
MOST, MOST_IMAGES, MOST_DOWNLOADS = 50, 20, 10
IMAGE_BYTES, BODY_CHARS = 1 << 20, 50_000
IMAGE = re.compile(r"!\[[^\n]*?\]\(image:([A-Za-z0-9_.-]+)\)")  # as in markdown.ts


class NewIn(_In):
    title: str
    platform: str


class DownloadIn(_In):
    label: str
    url: str


class TutorialIn(NewIn):
    body: str
    downloads: list[DownloadIn] = []
    enabled: bool = True


class ImageIn(_In):
    data: str  # base64


def _kind(data: bytes) -> tuple[str, str] | None:
    """By content, not by name. No SVG: it is a document that can contain scripts."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def _link(text: str) -> str:
    text = text.strip()
    try:
        u = urlsplit(text)
        ok = u.scheme.lower() in ("http", "https") and u.hostname and not u.username and u.port != 0
    except ValueError:
        ok = False
    if not ok or len(text) > 500 or not text.isprintable() or " " in text:
        raise bad("downloads", "下载链接要以 https:// 或 http:// 开头")
    return text


def _images(s: Session, t: Tutorial) -> dict[str, int]:
    return dict(s.execute(select(TutorialImage.name, func.length(TutorialImage.data)).where(
        TutorialImage.tutorial_id == t.id).order_by(TutorialImage.id)).all())


def _find(s: Session, tutorial_id: int) -> Tutorial:
    return _get(s, Tutorial, tutorial_id, "教程")


def _save(s: Session, t: Tutorial, d: TutorialIn) -> None:
    title, platform = visible_name("title", "标题", d.title), visible_name("platform", "适用平台", d.platform)
    body = d.body.replace("\r\n", "\n").strip()
    if len(body) > BODY_CHARS:
        raise bad("body", f"正文最多 {BODY_CHARS} 个字")
    if d.enabled and not body:
        raise bad("body", "正文还是空的，写好后再启用")
    if missing := set(IMAGE.findall(body)) - _images(s, t).keys():
        raise bad("body", f"正文里的图片不存在：{'、'.join(sorted(missing))}")
    if len(d.downloads) > MOST_DOWNLOADS:
        raise bad("downloads", f"下载链接最多 {MOST_DOWNLOADS} 个")
    t.downloads = [{"label": visible_name("downloads", "按钮文字", x.label), "url": _link(x.url)} for x in d.downloads]
    t.title, t.platform, t.enabled = title, platform, d.enabled
    if body != t.body.strip():
        t.body = body


@router.get("/tutorials")
def tutorials(request: Request):
    with request.app.state.db.read() as s:
        return {"image_bytes": IMAGE_BYTES, "tutorials": [
            {"id": t.id, "title": t.title, "platform": t.platform, "body": t.body, "downloads": t.downloads, "enabled": t.enabled,
             "images": [{"name": n, "size": size} for n, size in _images(s, t).items()]}
            for t in s.scalars(select(Tutorial).order_by(Tutorial.sort_order, Tutorial.id))]}


@router.post("/tutorials")
def add(request: Request, body: NewIn):
    """Hidden until somebody has written the text: pictures can only be added to a tutorial that exists."""
    with request.app.state.db.write() as s:
        if s.scalar(select(func.count()).select_from(Tutorial)) >= MOST:
            raise ApiError(409, "too_many", f"教程最多 {MOST} 篇")
        with audit.watch(s) as changes:
            last = s.scalar(select(func.max(Tutorial.sort_order))) or 0
            t = Tutorial(title=visible_name("title", "标题", body.title), body="", enabled=False, sort_order=last + 10,
                         platform=visible_name("platform", "适用平台", body.platform))
            s.add(t)
        audit.record(s, request.state.actor, "tutorial_added", t, changes=changes)
        return {"id": t.id}


@router.put("/tutorials/{tutorial_id}")
def edit(request: Request, tutorial_id: int, body: TutorialIn):
    with request.app.state.db.write() as s:
        t = _find(s, tutorial_id)
        with audit.watch(s) as changes:
            _save(s, t, body)
        if changes:
            audit.record(s, request.state.actor, "tutorial_changed", t, changes=changes)
    return {"id": tutorial_id}


@router.delete("/tutorials/{tutorial_id}")
def remove(request: Request, tutorial_id: int):
    with request.app.state.db.write() as s:
        t = _find(s, tutorial_id)
        audit.record(s, request.state.actor, "tutorial_deleted", t)
        s.delete(t)  # its pictures go with it
    return {"ok": True}


@router.put("/tutorials-order")
def order(request: Request, body: OrderIn):
    with request.app.state.db.write() as s:
        rows = {t.id: t for t in s.scalars(select(Tutorial))}
        if sorted(body.ids) != sorted(rows):
            raise ApiError(409, "changed_meanwhile", "教程已经有变化，请刷新后再调整顺序")
        for n, i in enumerate(body.ids, 1):
            rows[i].sort_order = n * 10
        audit.record(s, request.state.actor, "tutorials_ordered")
    return {"ok": True}


# ---------- pictures ----------
@router.post("/tutorials/{tutorial_id}/images")
def add_image(request: Request, tutorial_id: int, body: ImageIn) -> dict[str, Any]:
    try:
        data = base64.b64decode(body.data, validate=True)
    except ValueError:
        raise bad("data", "图片没有传完整，请重试") from None
    if len(data) > IMAGE_BYTES:
        raise bad("data", "图片不能超过 1 MB")
    if (kind := _kind(data)) is None:
        raise bad("data", "只支持 PNG、JPG、WebP 和 GIF 图片")
    with request.app.state.db.write() as s:
        t = _find(s, tutorial_id)
        if len(_images(s, t)) >= MOST_IMAGES:
            raise ApiError(409, "too_many", f"每篇教程最多 {MOST_IMAGES} 张图片，请先删除不用的")
        # Never the name of an earlier picture: browsers keep them for a day.
        name = f"{secrets.token_hex(6)}.{kind[0]}"
        s.add(TutorialImage(tutorial_id=t.id, name=name, mime=kind[1], data=data))
        audit.record(s, request.state.actor, "tutorial_image_added", t)
    return {"name": name, "size": len(data)}


def _image(s: Session, tutorial_id: int, name: str) -> TutorialImage:
    found = s.scalar(select(TutorialImage).where(TutorialImage.tutorial_id == tutorial_id, TutorialImage.name == name))
    if found is None:
        raise ApiError(404, "not_found", "图片已不存在")
    return found


@router.get("/tutorials/{tutorial_id}/images/{name}")
def image(request: Request, tutorial_id: int, name: str):
    with request.app.state.db.read() as s:
        x = _image(s, tutorial_id, name)
    return Response(x.data, media_type=x.mime, headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/tutorials/{tutorial_id}/images/{name}")
def remove_image(request: Request, tutorial_id: int, name: str):
    with request.app.state.db.write() as s:
        x, t = _image(s, tutorial_id, name), _find(s, tutorial_id)
        if name in IMAGE.findall(t.body):
            raise ApiError(409, "in_use", "正文里还在用这张图片，请先从正文里去掉并保存")
        s.delete(x)
        audit.record(s, request.state.actor, "tutorial_image_deleted", t)
    return {"ok": True}
