"""Portable drag-and-drop installer and shelf launcher for Maya 2024."""
import importlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def _take_studio():
    """Stop the old receiver before reloading its classes during an upgrade."""
    from PySide2 import QtWidgets

    windows = [w for w in QtWidgets.QApplication.topLevelWidgets()
               if w.objectName() == 'MotionStudioMaya' and hasattr(w, 'timer')]
    if any(getattr(w, 'busy', False) for w in windows):
        raise RuntimeError('请等动序完成当前操作后再安装。')
    state = None
    for panel in windows:
        if panel.isVisible() and hasattr(panel, 'rigs'):
            state = dict(geo=panel.saveGeometry(), rig=panel.rigs.currentText(), last=panel.last,
                         selected=(panel.selected() or {}).get('id'), status=panel.status.text(),
                         category=panel.category.currentText(), kind=panel.kind.currentText(),
                         search=panel.search.text(), people=panel.people.isChecked(),
                         ground=panel.ground.isChecked(), current=panel.current.isChecked())
        panel.timer.stop()
        panel.close()
        panel.deleteLater()
    return state


def _resume_studio(state):
    from maya_agent.rigs.integrated import studio_ui

    panel = studio_ui.show()
    panel.restoreGeometry(state['geo'])
    panel.last = state['last']
    if state['rig']:
        panel.rigs.setCurrentIndex(panel.rigs.findText(state['rig']))
    for name in ('people', 'ground', 'current'):
        getattr(panel, name).setChecked(state[name])
    if panel.verified:
        panel.category.setCurrentText(state['category'])
        panel.kind.setCurrentText(state['kind'])
        panel.search.setText(state['search'])
        for i in range(panel.table.topLevelItemCount()):
            item = panel.table.topLevelItem(i)
            if item.data(0, studio_ui.Q.Qt.UserRole)['id'] == state['selected']:
                panel.table.setCurrentItem(item)
                break
        panel.status.setText(state['status'])


def activate(force=False):
    location = str(ROOT)
    previous = sys.modules.get('maya_agent.rigs.integrated')
    if not force and getattr(previous, '_shelf_origin', None) == location:
        return ROOT
    if not (ROOT / 'motion_studio' / 'dist' / 'index.html').is_file():
        raise RuntimeError('请先解压完整插件包，保留 motion_studio、maya_agent 和安装插件.py 的相对位置。')
    # Old installs may still have the discontinued exchange window in memory.
    retired = 'maya_agent.rigs.mobile_io'
    window = getattr(sys.modules.get(retired + '.ui'), '_instance', None)
    if window is not None:
        import shiboken2
        if shiboken2.isValid(window):
            if window.busy:
                raise RuntimeError('请等当前互通任务完成后再安装。')
            window.close()
            window.deleteLater()
    for name in tuple(sys.modules):
        if name == retired or name.startswith(retired + '.'):
            sys.modules.pop(name)
    rigs = sys.modules.get('maya_agent.rigs')
    if hasattr(rigs, 'mobile_io'):
        del rigs.mobile_io
    studio = _take_studio() if 'maya_agent.rigs.integrated.studio_ui' in sys.modules else None
    # An older shelf may have loaded the retired dialog from this directory.
    # Its source no longer exists, so never try to reload its module.
    rig_panel = getattr(sys.modules.get('maya_agent.rigs.integrated.ui'), '_instance', None)
    legacy = getattr(rig_panel, 'motion_library', None)
    if legacy is not None:
        import shiboken2
        if shiboken2.isValid(legacy):
            legacy.close()
            legacy.deleteLater()
        del rig_panel.motion_library
    sys.modules.pop('maya_agent.rigs.integrated.motion_ui', None)
    if hasattr(previous, 'motion_ui'):
        del previous.motion_ui
    if location in sys.path:
        sys.path.remove(location)
    sys.path.insert(0, location)
    importlib.invalidate_caches()
    for package_name in ('maya_agent', 'maya_agent.rigs', 'max_mcp'):
        package = importlib.import_module(package_name)
        directory = str(ROOT.joinpath(*package_name.split('.')))
        paths = [directory] + [path for path in package.__path__ if path != directory]
        package.__path__[:] = paths
    names = [name for name in sys.modules if name == 'maya_agent.rigs' or name.startswith('maya_agent.rigs.')
             or name in ('max_mcp.batch_client', 'max_mcp.biped_retarget', 'max_mcp.biped_keys', 'max_mcp.connection')]
    for name in names:
        module = sys.modules[name]
        directory = ROOT.joinpath(*name.split('.'))
        if hasattr(module, '__path__') and directory.is_dir():
            module.__path__[:] = [str(directory)]
    for name in sorted(names, key=lambda value: (-value.count('.'), value)):
        importlib.reload(sys.modules[name])
    for name in ('maya_agent.rigs.custom_body.definition', 'maya_agent.rigs.custom_body.builder',
                 'maya_agent.rigs.custom_body', 'maya_agent.rigs.integrated',
                 'maya_agent.rigs.integrated.builder', 'maya_agent.rigs.integrated.ui'):
        importlib.reload(importlib.import_module(name))
    integrated = importlib.import_module('maya_agent.rigs.integrated')
    if 'maya_agent.rigs.integrated.studio_transfer' in sys.modules:
        importlib.reload(sys.modules['maya_agent.rigs.integrated.studio_transfer'])
    integrated._shelf_origin = location
    if studio:
        _resume_studio(studio)
    return ROOT


def show_studio():
    activate()
    from maya_agent.rigs.integrated.studio_ui import show as open_studio
    return open_studio()


def show():
    activate()
    from maya_agent.rigs.integrated import show_ui
    return show_ui()


def install():
    import maya.cmds as cmds
    import maya.mel as mel

    activate(force=True)
    shelf = 'CustomBodyRig'
    top = mel.eval('$tmp=$gShelfTopLevel')
    if not cmds.shelfLayout(shelf, exists=True):
        cmds.shelfLayout(shelf, parent=top)

    def shortcut(label, icon, overlay, tip, entry, aliases=()):
        command = 'import runpy\nrunpy.run_path({!r})[{!r}]()'.format(str(ROOT / '安装插件.py'), entry)
        options = dict(label=label, image=icon, imageOverlayLabel=overlay,
                       sourceType='python', annotation=tip, command=command)
        buttons = [node for node in cmds.shelfLayout(shelf, query=True, childArray=True) or []
                   if cmds.objectTypeUI(node) == 'shelfButton'
                   and cmds.shelfButton(node, query=True, label=True) in (label,) + aliases]
        if buttons:
            cmds.shelfButton(buttons[0], edit=True, **options)
        else:
            cmds.shelfButton(parent=shelf, **options)

    shortcut('集成角色绑定', 'kinJoint.png', '集成绑定', '集成角色绑定 · 创建和管理角色控制器', 'show')
    shortcut('动序', 'out_timeEditorClip.png', '动序', '动序 · 动作库与标准 A Pose', 'show_studio',
             aliases=('动序动作库',))
    # Remove only our previous installer shortcut, keeping other shelf tools intact.
    for node in cmds.shelfLayout(shelf, query=True, childArray=True) or []:
        if (cmds.objectTypeUI(node) == 'shelfButton'
                and cmds.shelfButton(node, query=True, label=True) == '手机动画互通'
                and '安装手机互通.py' in cmds.shelfButton(node, query=True, command=True)):
            cmds.deleteUI(node, control=True)
    cmds.shelfTabLayout(top, edit=True, selectTab=shelf)
    cmds.saveShelf(shelf, (Path(cmds.internalVar(userShelfDir=True)) / ('shelf_' + shelf)).as_posix())
    return show()


def onMayaDroppedPythonFile(*args):
    return install()


if __name__ == '__main__':
    install()
