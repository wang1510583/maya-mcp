"""Optional end-to-end workstation test. Uses a disposable service and Maya batch."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import time

HERE = Path(__file__).resolve().parents[1]


def verify():
    import maya.cmds as c
    from unittest.mock import patch

    sys.path.insert(0, str(HERE.parent))
    from maya_agent.rigs.integrated import motion_library as ml
    from maya_agent.rigs.integrated import studio_client as api, studio_solve as solve

    if not c.about(batch=True) or not api.online() or api.endpoint()[0] != 8797:
        raise RuntimeError("This test requires its private batch and loopback service.")
    c.scriptEditorInfo(
        e=True, suppressResults=True, suppressWarnings=True, suppressInfo=True
    )
    try:
        c.loadPlugin("mtoa", quiet=True)
    except RuntimeError:
        pass
    c.file(
        os.environ["MS_SCENE"],
        open=True,
        force=True,
        executeScriptNodes=False,
        prompt=False,
        loadReferenceDepth="none",
    )
    c.evaluationManager(mode="off")
    c.currentUnit(time="ntscf", linear="cm", angle="deg")
    c.autoKeyframe(state=False)
    c.undoInfo(state=True)
    (root,) = ml.roots()

    def tracks():
        return ml.capture(root, True)["tracks"]

    def find(key):
        return next(row for row in api.call("library")["motions"] if row["id"] == key)

    before = tracks()
    # The pose button acts on the rig, without a catalog selection or an upload.
    from types import SimpleNamespace
    from unittest.mock import Mock
    from maya.api import OpenMaya as om
    from maya_agent.rigs.integrated import studio_ui

    panel = SimpleNamespace(root=lambda: root, confirm=Mock(return_value=False), status=Mock())
    studio_ui.Panel.restore_pose(panel)
    assert panel.confirm.called and not panel.status.setText.called and tracks() == before
    panel.confirm.return_value = True
    now = om.MTime(c.currentTime(q=True), om.MTime.uiUnit()).asUnits(om.MTime.k6000FPS)
    studio_ui.Panel.restore_pose(panel)
    restored = tracks()
    def other(row):
        return [(k[0], k[1]) for k in row["curve"]["keys"] if abs(k[0] - now) > 1e-6]

    for key, old in before.items():
        if key.startswith(("mode/", "master.")):
            assert restored[key] == old, key
        if "curve" in old:
            assert other(old) == other(restored[key]), key
    c.undo()
    assert tracks() == before
    c.redo()
    assert tracks() == restored
    c.undo()
    assert tracks() == before
    item = find(api.send_native(root, "QA", True)["id"])
    clip, _, _ = api.native(root, item, True)
    assert clip["tracks"] == before
    ml.apply(root, clip, True, True)
    assert tracks() == before
    c.undo()
    assert tracks() == before
    from maya_agent.rigs.integrated.studio_transfer import Receiver

    receiver = Receiver()
    info = receiver.heartbeat(root)
    session = api.call("maya/heartbeat", info)["session"]
    try:
        request = dict(session=session, rig=info["selected"], kind="original",
                       start="source", motion=item["id"])
        job = api.call("maya/deliver", request)
        event = api.call("maya/heartbeat", receiver.heartbeat(root))["job"]
        assert event["id"] == job["id"]
        receiver.run(event, lambda fn: fn(None), True, True)
        delivery = api.call("maya/delivery/" + job["id"])
        assert delivery["status"] == "done", delivery
        assert tracks() == before
        c.undo()
        assert tracks() == before
        assert not api.call("maya/heartbeat", info)["job"]
    finally:
        api.call("maya/bye", {"client": info["client"]})

    result = dict(tracks=len(before), native=ml.describe(clip), pose=True, delivery=True, fbx=[])
    hand = ml.motion_rig(root, True)['parts'].get('hand_L', {})
    if [len(chain) for chain in hand.get('chains', [])] == [3]*5 and hand.get('native_zero'):
        import runpy
        regression = runpy.run_path(str(HERE / "tests" / "partial_native.py"))
        result['partial'] = regression['run'](root, ml.capture(root, True))
        assert tracks() == before
    for f in json.loads(os.environ["MS_FBX"]):
        row = find(api.upload(Path(f).read_bytes(), Path(f).name)["id"])
        group = solve.skeleton(row)["group"]
        assert len(c.listRelatives(group, ad=True, type="joint")) == 57
        c.undo()
        assert not c.objExists(group)

        def cancel(*_):
            raise InterruptedError()

        try:
            solve.apply(root, row, progress=cancel)
        except InterruptedError:
            pass
        else:
            raise AssertionError("Cancel did not abort the operation")
        assert tracks() == before
        samples = []
        targets = {}

        def record(i, solver, nodes, world):
            if not targets:
                for side in ("L", "R"):
                    for part in ("leg_" + side, "arm_" + side):
                        targets[nodes[part][2]] = solver.chains[part][2]
                        if part.startswith("arm_"):
                            targets[nodes[part][1]] = solver.chains[part][1]
            samples.append([solve.position(world[idx]) for idx in targets.values()])

        job = solve.plan(root, row)
        written = set(job[4]["studioChannels"])
        keep = job[4]["studioKeep"]
        # Reproduce the interactive cache failure even in batch DG mode.
        # At fixed Maya time these plugs can keep the first pose's matrix.
        inverse_plugs = {
            job[0]["parts"]["arm_" + side]["controls"]["pole_locator"]
            + ".parentInverseMatrix[0]"
            for side in ("L", "R")
        }
        frozen = {}
        get_attr = c.getAttr

        def cached(plug, *args, **kwargs):
            if plug in inverse_plugs and not args and not kwargs:
                if plug not in frozen:
                    frozen[plug] = get_attr(plug)
                return frozen[plug]
            return get_attr(plug, *args, **kwargs)

        with patch.object(c, "getAttr", cached):
            result_row = solve.apply(root, row, 20, check=record)
        assert len(samples) == len(row["times"])
        reexport = tracks()
        active = {k: v for k, v in reexport.items() if k in written}
        assert ml._times(active) == [round(2000 + t * 6000) for t in row["times"]]
        for key, value in before.items():
            if key.partition(".")[0] in keep:
                assert reexport.get(key) == value, key
        t0 = c.currentTime(q=True)
        maximum = 0.0
        c.undoInfo(stateWithoutFlush=False)
        try:
            for t, expected in zip(row["times"], samples):
                c.currentTime(20 + 60 * t)
                for node, goal in zip(targets, expected):
                    maximum = max(
                        maximum,
                        (solve.position(solve.live._frame(node)) - goal).length(),
                    )
        finally:
            c.currentTime(t0)
            c.undoInfo(stateWithoutFlush=True)
        assert maximum < 0.02, maximum
        c.undo()
        assert tracks() == before
        c.redo()
        assert tracks() == reexport
        c.undo()
        assert tracks() == before
        result["fbx"].append(dict(result_row, elbowWristAnkleMaxCm=maximum))
    return result


def run():
    import argparse

    sys.path.insert(0, str(HERE))
    import worker

    parser = argparse.ArgumentParser(
        description="Verify a trusted, animated single-rig scene in isolated Maya."
    )
    parser.add_argument("scene", type=Path)
    parser.add_argument("fbx", type=Path, nargs="+")
    args = parser.parse_args()
    if not worker.MAYA:
        raise ValueError("Maya not found")
    with tempfile.TemporaryDirectory(prefix="maya-studio-qa-") as tmp:
        work = Path(tmp)
        report = work / "result.json"
        env = dict(
            os.environ,
            MOTION_STUDIO_DATA=str(work / "catalog"),
            RIG_MOTION_DIR=str(work / "empty"),
            MAYA_APP_DIR=str(work / "maya"),
            MAYA_SKIP_USERSETUP_PY="1",
            MAYA_DISABLE_OPENCL="1",
            MAYA_DISABLE_ADP="1",
            MAYA_DISABLE_CIP="1",
            MAYA_DISABLE_CER="1",
            MAYA_ENABLE_LEGACY_VIEWPORT="1",
            MS_SCRIPT=str(Path(__file__).resolve()),
            MS_REPORT=str(report),
            MS_SCENE=args.scene.resolve(strict=True).as_posix(),
            MS_FBX=json.dumps([str(f.resolve(strict=True)) for f in args.fbx]),
        )
        for k in ("PYTHONPATH", "PYTHONHOME", "MAYA_SCRIPT_PATH"):
            env.pop(k, None)

        def service(*options):
            subprocess.run(
                [sys.executable, "launch.py", *options], cwd=HERE, env=env, check=True
            )

        mel = work / "verify.mel"
        mel.write_text(
            "python(\"import os,runpy;runpy.run_path(os.environ['MS_SCRIPT'],run_name='__main__')\");\n"
        )
        service("--no-open", "--port", "8797")
        try:
            subprocess.run(
                [
                    worker.MAYA,
                    "-batch",
                    "-noAutoloadPlugins",
                    "-script",
                    mel.as_posix(),
                ],
                cwd=work,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=600,
                check=True,
            )
            result = json.loads(report.read_bytes())
            if "error" in result:
                raise RuntimeError(result["error"])
            print("PASS", result)
        finally:
            service("--stop")
            # The port closes before the server process finishes releasing
            # its Windows log handle. Wait for it before TemporaryDirectory exits.
            log = work / "catalog" / "service.log"
            for _ in range(50):
                try:
                    log.rename(log.with_suffix(".closed"))
                    break
                except PermissionError:
                    time.sleep(0.1)
                except FileNotFoundError:
                    break


if __name__ == "__main__":
    if os.environ.get("MS_REPORT") and "maya.cmds" in sys.modules:
        try:
            data = verify()
        except BaseException:
            data = {"error": traceback.format_exc()}
        Path(os.environ["MS_REPORT"]).write_text(json.dumps(data))
    else:
        run()
