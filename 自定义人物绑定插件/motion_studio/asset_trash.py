"""Permanent deletion of archived library copies, scoped to the confirmed IDs."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import library as lib
import maya_delivery
import worker


def _project_refs(kind):
    refs = {}
    for path in lib.PROJECTS.glob("*.json"):
        try:
            doc = lib.read(path)
            data = doc["data"]
            if kind == "actor":
                used = [data.get("actor"), data.get("source")]
            else:
                used = [data.get("selected")]
                used.extend(c["motion"] for t in data.get("tracks", []) for c in t["clips"])
            for key in used:
                if key:
                    refs.setdefault(key, "工程「" + doc["name"] + "」正在使用")
        except (ValueError, TypeError, OSError, AttributeError, KeyError) as exc:
            raise ValueError("无法核对工程 " + path.name + "，暂未删除。") from exc
    return refs


def _review(req, records, kind):
    ids = req.get("ids")
    lib.require(isinstance(ids, list) and 0 < len(ids) <= len(records), "请重新选择回收站中的项目")
    keys = sorted({lib.identifier(k) for k in ids})
    lib.require(len(keys) == len(ids), "重复的项目编号")
    for k in keys:
        row = records.get(k)
        lib.require(row and row.get("archived") is True and row.get("id") == k,
                    "回收站内容已变化，请刷新后重新确认。")
    refs = _project_refs(kind)
    draft = req.get("used", [])
    lib.require(isinstance(draft, list), "工程引用格式错误")
    for k in draft:
        refs.setdefault(lib.identifier(k), "当前剪辑正在使用")
    for job in worker.HISTORY:
        if job.get("status") in ("running", "queued"):
            for k in ([job["actor"]] if kind == "actor" else job.get("inputs", [])):
                refs[k] = "后台正在处理"
    for actor, motion in worker.PENDING:
        refs[actor if kind == "actor" else motion] = "后台正在处理"
    for k in maya_delivery.active_assets(kind):
        refs[k] = "正在传送至 Maya"
    eligible = [k for k in keys if k not in refs]
    blocked = [dict(id=k, reason=refs[k]) for k in keys if k in refs]
    # Revalidate under the catalog lock at confirmation, including restored
    # records, renamed items, project references and background jobs.
    snapshot = [kind, [records[k] for k in keys], blocked]
    token = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return dict(token=token, eligible=eligible, blocked=blocked)


def _assets(rows):
    for row in rows:
        asset = row.get("asset")
        if asset:
            for item in [asset, *asset.get("textures", [])]:
                key = lib.identifier(item["sha256"])
                lib.require(len(key) == 64, "角色文件校验号无效")
                yield lib.ACTORS / "_assets" / key


def _motion_files(db, removed):
    keys = {row["id"] for row in removed}
    # Several FBX takes or mappings may depend on the same stored original.
    retained = {lib.motion_path(row) for row in db["motions"].values()}
    files = {lib.motion_path(row) for row in removed} - retained
    for path in list(files):
        if path.suffix == ".rigmotion" and path.is_file():
            _check_path(path)
            with path.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            if sha[:24] == path.stem:
                files.add(lib.MOTIONS / ".rigprofiles" / (sha + ".json"))
    for key in keys:
        files.add(lib.standard_path(key))
    for row in db["characters"].values():
        if "nativeSources" in row:
            row["nativeSources"] = [k for k in row["nativeSources"] if k not in keys]
        folder = lib.ACTORS / lib.identifier(row["id"])
        _check_path(folder)
        if not folder.is_dir():
            continue
        for rev in folder.iterdir():
            if not rev.name.isdecimal():
                continue
            _check_path(rev)
            if not rev.is_dir():
                continue
            for path in rev.glob("*.gz"):
                key, _, suffix = path.name.partition(".")
                if key in keys and (suffix == "gz" or re.fullmatch(r"motion-studio-[\w.-]+\.gz", suffix)):
                    files.add(path)
    return files


def _check_path(path):
    # Never use client paths, Maya scene locations, or linked directories.
    lib.require(path.is_relative_to(lib.DATA) and path.resolve() == path
                and path != lib.DATA and not path.is_symlink(), "库内路径异常，已取消删除。")


def _commit(db, files, folders):
    paths = []
    for path in sorted(files | folders):
        _check_path(path)
        if path.exists():
            lib.require(path.is_dir() if path in folders else path.is_file(), "库内文件类型异常")
            paths.append(path)
    # Stage by rename on the same volume. If any move or the atomic catalog
    # write fails, put every original back before releasing the catalog lock.
    temp = Path(tempfile.mkdtemp(dir=lib.DATA, prefix=".purge-"))
    moved = []
    try:
        for path in paths:
            slot = temp / str(len(moved))
            path.rename(slot)
            moved.append((slot, path))
        lib.atomic(lib.DB, db)
    except BaseException:
        for slot, path in reversed(moved):
            slot.rename(path)
        temp.rmdir()
        raise
    try:
        shutil.rmtree(temp)
        return ""
    except OSError:
        return "目录记录已删除，部分占用中的文件未能释放，请检查服务器临时目录 " + temp.name


def update(req):
    kind = req.get("kind")
    lib.require(kind in ("motion", "actor"), "请选择动作或角色回收站")
    with ExitStack() as locks:
        if kind == "actor" and req["op"] == "purge":
            # Serialize with content-addressed uploads before counting owners.
            import actor_import
            import fbx_pose_export
            locks.enter_context(actor_import.LOCK)
            locks.enter_context(fbx_pose_export._LOCK)
        locks.enter_context(lib.LOCK)
        db = lib.read(lib.DB)
        records = db["motions" if kind == "motion" else "characters"]
        plan = _review(req, records, kind)
        if req["op"] == "purgeReview":
            return plan
        lib.require(req["op"] == "purge" and req.get("token") == plan["token"],
                    "回收站内容或引用已变化，请重新确认。")
        lib.require(plan["eligible"], "所选内容仍在使用，未删除。")
        removed = [records.pop(k) for k in plan["eligible"]]
        folders = set()
        if kind == "motion":
            files = _motion_files(db, removed)
        else:
            folders = {lib.ACTORS / row["id"] for row in removed}
            files = set(_assets(removed)) - set(_assets(records.values()))
        warning = _commit(db, files, folders)
        return dict(deleted=plan["eligible"], blocked=plan["blocked"], warning=warning)
