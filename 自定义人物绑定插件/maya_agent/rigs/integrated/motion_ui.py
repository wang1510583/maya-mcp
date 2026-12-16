"""Local motion browser for the integrated rig."""
import os

from PySide2 import QtCore, QtWidgets as W
import maya.cmds as c

from . import motion_library as lib
from . import standard_pose as pose

FOLDER = 'integratedRigMotionFolder'
EXT = '.rigmotion'


def _filename(name):
    name = name.strip()
    base = name[:-len(EXT)] if name.lower().endswith(EXT) else name
    if (not base or base.endswith(('.', ' ')) or
            any(ch in '/\\:*?"<>|' or ord(ch) < 32 for ch in base)):
        raise ValueError('请填写有效的动作名称。')
    return base + EXT


class Library(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('动作库')
        self.resize(480, 460)
        self.folder = (c.optionVar(q=FOLDER) if c.optionVar(exists=FOLDER) else
                       os.path.join(c.internalVar(userAppDir=True), 'RigMotions'))
        layout = W.QVBoxLayout(self)
        def row():
            line = W.QHBoxLayout()
            layout.addLayout(line)
            return line
        def button(line, text, fn):
            b = W.QPushButton(text)
            b.clicked.connect(lambda: self.run(fn))
            line.addWidget(b)
            return b
        line = row()
        line.addWidget(W.QLabel('角色'))
        self.rigs = W.QComboBox()
        line.addWidget(self.rigs, 1)
        button(line, '刷新', self.refresh)
        line = row()
        self.reference = W.QLabel()
        line.addWidget(self.reference, 1)
        self.toggle = button(line, '启用系统参考', self.toggle_reference)
        button(line, '恢复标准 A Pose', self.restore_pose)
        self.rigs.currentTextChanged.connect(self.update_reference)
        line = row()
        self.path = W.QLineEdit()
        self.path.setReadOnly(True)
        line.addWidget(self.path, 1)
        button(line, '选择库目录…', self.choose)
        self.items = W.QListWidget()
        self.items.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.items.customContextMenuRequested.connect(lambda pos: self.run(lambda: self.menu(pos)))
        self.items.setToolTip('右键点击动作可重命名或删除。')
        layout.addWidget(self.items, 1)
        self.info = W.QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.items.itemSelectionChanged.connect(lambda: self.run(self.inspect))
        self.ground = W.QCheckBox('保持脚部 IK 落地和手部撑地')
        self.ground.setToolTip('按原动作关键时刻修正落脚高度。世界 IK 手腕固定且接触地面时，按角色手部高度调整身体。')
        self.ground.setChecked(True)
        layout.addWidget(self.ground)
        self.helpers = button(layout, '选择脊柱和颈部辅助控制器（编辑原曲线）',
                              lambda: lib.adapt.select_helpers(self.root()))
        advanced = W.QToolButton()
        advanced.setText('高级设置')
        advanced.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        advanced.setArrowType(QtCore.Qt.RightArrow)
        advanced.setCheckable(True)
        layout.addWidget(advanced)
        record = button(layout, '记录参考姿态', self.calibrate)
        record.hide()
        advanced.toggled.connect(record.setVisible)
        advanced.toggled.connect(lambda open_: advanced.setArrowType(
            QtCore.Qt.DownArrow if open_ else QtCore.Qt.RightArrow))
        line = row()
        button(line, '导出动作…', self.export)
        button(line, '导入所选动作', self.apply)
        self.status = W.QLabel('右键点击动作可重命名或删除。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh()

    def run(self, fn):
        try:
            fn()
        except Exception as exc:
            self.status.setText('操作失败，' + str(exc))
            c.warning('动作库：' + str(exc))

    def root(self):
        root = self.rigs.currentText()
        if root not in lib.roots():
            raise ValueError('请刷新后选择角色。')
        return root

    def refresh(self, select=None):
        if select is None and self.path.text() == self.folder:
            select = self.selection()
        current = self.rigs.currentText()
        self.rigs.clear()
        self.rigs.addItems(lib.roots())
        self.rigs.setCurrentText(current)
        self.update_reference()
        self.path.setText(self.folder)
        self.items.clear()
        if os.path.isdir(self.folder):
            with os.scandir(self.folder) as entries:
                self.items.addItems(sorted(e.name for e in entries if e.name.lower().endswith(EXT)
                                           and e.is_file(follow_symlinks=False)))
        if self.items.count():
            names = [self.items.item(i).text() for i in range(self.items.count())]
            self.items.setCurrentRow(names.index(select) if select in names else 0)
        else:
            self.info.setText('当前目录还没有动作。')

    def choose(self):
        folder = W.QFileDialog.getExistingDirectory(self, '选择动作库目录', self.folder)
        if folder:
            self.folder = folder
            c.optionVar(sv=(FOLDER, folder))
            self.refresh()

    def selection(self):
        items = self.items.selectedItems()
        return items[0].text() if items else None

    def selected(self):
        filename = self.selection()
        if not filename:
            raise ValueError('请先选择一个动作。')
        return lib.load(os.path.join(self.folder, filename))

    def inspect(self):
        self.info.clear()
        if self.selection():
            clip = self.selected()
            self.info.setText(lib.describe(clip)+'，'+lib.adapt.time_label(clip['time']))

    def menu(self, pos):
        item = self.items.itemAt(pos)
        if item is None:
            return
        self.items.setCurrentItem(item, QtCore.QItemSelectionModel.ClearAndSelect)
        filename = item.text()
        menu = W.QMenu(self)
        rename = menu.addAction('重命名')
        delete = menu.addAction('删除')
        action = menu.exec_(self.items.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if action == rename:
            self.rename_motion(filename)
        elif action == delete:
            self.delete_motion(filename)

    def prompt_name(self, title, original=''):
        name = original[:-len(EXT)]
        while True:
            name, ok = W.QInputDialog.getText(self, title, '动作名称', W.QLineEdit.Normal, name)
            if not ok:
                return None
            try:
                filename = _filename(name)
            except ValueError as exc:
                W.QMessageBox.warning(self, title, str(exc))
                continue
            if (os.path.normcase(filename) == os.path.normcase(original) or
                    not os.path.lexists(os.path.join(self.folder, filename))):
                return filename
            W.QMessageBox.warning(self, title, '已有同名动作，请换一个名称。')

    def rename_motion(self, filename):
        new = self.prompt_name('重命名动作', filename)
        if not new or new == filename:
            return
        file = QtCore.QFile(os.path.join(self.folder, filename))
        if not file.rename(os.path.join(self.folder, new)):
            raise OSError('重命名失败，' + file.errorString())
        self.refresh(new)
        self.status.setText('已重命名为 ' + new)

    def delete_motion(self, filename):
        if not self.confirm('将动作“{}”移到回收站？\n不会删除场景中的动画。'.format(filename)):
            return
        file = QtCore.QFile(os.path.join(self.folder, filename))
        if not file.moveToTrash():
            raise OSError('无法移到回收站，' + file.errorString())
        self.refresh()
        self.status.setText('已移到回收站 ' + filename)

    def confirm(self, text):
        return W.QMessageBox.question(self, '动作库', text, W.QMessageBox.Yes | W.QMessageBox.No,
                                      W.QMessageBox.No) == W.QMessageBox.Yes

    def update_reference(self):
        root = self.rigs.currentText()
        valid = root and c.objExists(root+'.integratedRigData')
        self.helpers.setVisible(bool(valid and lib.adapt.existing(root).get('helpers')))
        standard = valid and pose.read(root) and not pose.manual(root)
        manual = valid and pose.manual(root)
        self.reference.setText('当前参考  ' + ('系统 A Pose' if standard else '手动姿态' if manual
                                              else '绑定零位' if valid else '未选择角色'))
        self.toggle.setVisible(bool(valid and (not standard or c.objExists(root+'.'+lib.PROFILE))))
        self.toggle.setText('改用手动参考' if standard else '启用系统参考')

    def toggle_reference(self):
        root = self.root()
        system = pose.manual(root) or not pose.read(root)
        lib.select_reference(root, system)
        self.update_reference()
        self.status.setText('已切换参考，当前姿态和关键帧未改动。保存场景即可保留设置。')

    def restore_pose(self):
        root = self.root()
        message = ('将 {} 恢复到系统 A Pose？\n保留普通控制器的位移和模式，调整旋转及 IK 位置。'
                   '\n已有动画的通道只在当前帧写键，未打键通道会更改静态值。可用 Ctrl+Z 撤销。')
        if self.confirm(message.format(root)):
            count, keyed = pose.restore(root)
            self.update_reference()
            self.status.setText('已恢复标准 A Pose。调整 {} 条通道，当前帧写入 {} 个键。'.format(count, keyed))

    def calibrate(self):
        root = self.root()
        if self.confirm('为 '+root+' 记录当前旋转作为动作参考姿态？\n各角色应摆成相同姿势，例如 A Pose，模式均为 0。\n将替换旧参考，不会修改关键帧或蒙皮。'):
            count = lib.calibrate(root)
            self.update_reference()
            self.status.setText('已记录 {} 条旋转通道，保存场景后保留。'.format(count))

    def export(self):
        root = self.root()
        filename = self.selection()
        overwrite = False
        if filename:
            dialog = W.QMessageBox(self)
            dialog.setWindowTitle('导出动作')
            dialog.setText('要覆盖所选动作“{}”，还是另存为新动作？'.format(filename))
            dialog.setInformativeText('覆盖会替换该动作文件，无法通过 Maya 撤销。')
            replace = dialog.addButton('覆盖所选动作', W.QMessageBox.DestructiveRole)
            create = dialog.addButton('另存为新动作', W.QMessageBox.AcceptRole)
            cancel = dialog.addButton('取消', W.QMessageBox.RejectRole)
            dialog.setDefaultButton(create)
            dialog.setEscapeButton(cancel)
            dialog.exec_()
            choice = dialog.clickedButton()
            dialog.deleteLater()
            if choice not in (replace, create):
                return
            overwrite = choice == replace
        if not overwrite:
            filename = self.prompt_name('导出新动作')
            if not filename:
                return
        path = os.path.join(self.folder, filename)
        if overwrite and (not os.path.isfile(path) or os.path.islink(path)):
            raise ValueError('所选动作已移动或删除，请刷新后再试。')
        clip = lib.save(root, path, overwrite=overwrite)
        self.refresh(filename)
        self.status.setText(('已覆盖 ' if overwrite else '已导出 ') + filename + '，' + lib.describe(clip))

    def apply(self):
        root, clip = self.root(), self.selected()
        count, notes = lib.preview(root, clip)
        message = ('将“{}”导入 {}？\n{}。\n替换 {} 条已有曲线及对应静态通道，保留原播放时长。'
                   '\n通用部件按绑定编号匹配，请确认两边顺序一致。\n可用 Ctrl+Z 整体撤销。')
        if notes:
            message += '\n\n'+'\n'.join(notes)
        if clip.get('standardPose') and pose.manual(root):
            message += '\n此动作会启用系统 A Pose，原手动参考可切换回来。'
        if self.confirm(message.format(self.items.currentItem().text(), root, lib.describe(clip), count)):
            result = lib.apply(root, clip, self.ground.isChecked())
            self.update_reference()
            self.status.setText('已导入 {}。校准 {} 个控制器，修正 {} 个落地时刻。'.format(
                lib.describe(clip), result['aligned'], result['planted']))


def show(parent):
    dialog = getattr(parent, 'motion_library', None)
    if dialog is None:
        dialog = parent.motion_library = Library(parent)
    else:
        dialog.refresh()
    dialog.show()
    dialog.raise_()
    return dialog
